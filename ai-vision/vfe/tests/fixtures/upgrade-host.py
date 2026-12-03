"""Run the browser's copied Bash block on an isolated host with recording tools."""

import base64
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile


DB_ID = "sha256:" + "b" * 64
EXT_DB = {
    "DB_ENGINE": "aivision_backend.db_backends.mysql_connector_oceanbase", "DB_NAME": "aivision",
    "DB_HOST": "db.example", "DB_PORT": "2881", "DB_USER": "root@aivision", "DB_PASSWORD": "synthetic:$cash$$token",
}
EXT_DRIFT = {
    "external-target-host": ("DB_HOST", "changed.example"),
    "external-target-password": ("DB_PASSWORD", "changed-secret"),
    "external-target-name": ("DB_NAME", "other_db"),
}


def database_pin(scenario):
    image = "seekdb" if scenario.startswith("seekdb-") else "oceanbase-ce"
    return "oceanbase/" + image + "@sha256:" + "d" * 64


def db_storage(scenario, ns):
    if scenario.startswith("seekdb-"):
        return [("aivforge-seekdb-data-" + ns, "/var/lib/seekdb")]
    name = "retained-private-data" if scenario == "blueprint-retained-volume" else "aivforge-ob-data-" + ns
    return [(name, "/root/ob"), ("aivforge-ob-config-" + ns, "/root/.obd/cluster")]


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
        if args[0] == "generate":
            if os.environ.get("TEST_RELEASE_AIV"):
                sys.exit(subprocess.run([os.environ["TEST_RELEASE_AIV"], *args]).returncode)
            output = Path(args[args.index("--output") + 1])
            source = root / "meta"
            if scenario.startswith("blueprint-"):
                assert Path(args[args.index("--file") + 1]) == root / "original.yaml"
            if scenario == "blueprint-new-source":
                source = root / "NEW"
            services = {"data-backend":{"volumes":[{"type":"bind", "source":str(source), "target":"/var/lib/signoz"}]}}
            if not scenario.startswith("external"):
                assert "OB_IMAGE=" + database_pin(scenario) in args
                services["database"] = {"image": "oceanbase/oceanbase-ce:latest" if scenario=="candidate-db-image-change" else database_pin(scenario)}
            if scenario.startswith("external"):
                connection = dict(EXT_DB)
                if scenario in EXT_DRIFT:
                    field, value = EXT_DRIFT[scenario]
                    connection[field] = value
                services["backend"] = {"environment": {k:v.replace("$", "$$") for k,v in connection.items()}}
            volumes = {}
            if "database" in services:
                mounts = []
                for i, (name, target) in enumerate(db_storage(scenario, os.environ["TEST_NS"])):
                    alias = "retained-" + str(i)
                    volumes[alias] = {"name":"fresh-empty-volume" if scenario == "blueprint-new-db-volume" and i == 0 else name}
                    mounts.append({"type":"volume", "source":alias, "target":target})
                services["database"]["volumes"] = mounts
                if scenario.startswith("seekdb-"):
                    sources = [dict(m) for m in mounts]
                    if scenario == "seekdb-new-initializer-volume":
                        volumes["fresh"] = {"name":"empty-initializer-data"}
                        sources[0]["source"] = "fresh"
                    services["database-initialize"] = {**services["database"], "volumes":sources}
            if scenario == "blueprint-readonly-meta":
                services["data-backend"]["volumes"][0]["read_only"] = True
            (output / "compose.yaml").write_text(json.dumps({"services":services, "volumes":volumes}))
        if args[0] == "cast":
            if os.environ["TEST_MODE"] != "kubernetes" and "--file" not in args:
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
        if resource == "service":
            assert scenario.startswith("managed-ingress-")
            assert args[args.index("get") + 2] == "aivision-ingress"
            assert args[args.index("--namespace") + 1] == os.environ["TEST_NS"]
            if scenario == "managed-ingress-missing":
                sys.exit(1)
            objects["service"] = {"spec": {"type": "NodePort", "ports": [
                {"name": "websecure", "port": 443, "nodePort": 31443 if scenario == "managed-ingress-https-drift" else 30443},
                {"name": "web", "port": 80, "nodePort": 30180 if scenario == "managed-ingress-http-drift" else 30080},
            ]}}
        print(json.dumps(objects[resource]))
        return
    mode = os.environ["TEST_MODE"]
    ns = os.environ["TEST_NS"]
    if args[0] == "compose":
        if os.environ.get("TEST_RELEASE_AIV"):
            sys.exit(subprocess.run([os.environ["TEST_RELEASE_COMPOSE"], *args]).returncode)
        if args != ["compose", "version"]:
            source = Path(args[args.index("--file") + 1]).read_text()
            if "--no-interpolate" in args:
                print(json.dumps({"x-blueprint": json.loads(source.split("x-blueprint:\n", 1)[1])}))
            else:
                print(source)
        return
    if args[0] == "ps":
        if scenario != "missing-containers":
            print(args[-1].split("=")[-1])
        return
    if scenario == "missing-containers" or (args[0] == "volume" and scenario == "missing-volume"):
        sys.exit(1)
    key = args[-1]
    if args[:2] == ["version", "--format"]:
        print("linux/arm64" if scenario == "db-platform-change" else "linux/amd64")
        return
    if args[:2] == ["image", "inspect"]:
        assert key in (DB_ID, database_pin(scenario)), "a mutable database tag must not be resolved or pulled"
        foreign = "mirror.example/other/oceanbase@sha256:" + "a" * 64
        refs = [foreign] if scenario == "unresolved-db-image" else [foreign, database_pin(scenario)]
        if scenario == "ambiguous-db-image":
            refs.append("oceanbase/oceanbase-ce@sha256:" + "f" * 64)
        image_id = "sha256:" + "0" * 64 if key == database_pin(scenario) and scenario == "different-db-image" else DB_ID
        print(json.dumps([{"Id": image_id, "RepoDigests": refs, "Os": "linux", "Architecture": "amd64"}]))
        return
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
        mounts.append({"Type": "bind", "Source": str(source), "Destination": "/var/lib/signoz", "RW": True})
    if mode == "compose" and key == "diagnosis":
        mounts.append({"Type": "volume", "Name": "aivforge-runtime-" + ns, "Destination": "/run/aivision"})
    if key in ("oceanbase", "database"):
        mounts = [
            {"Type": "volume", "Name": name, "Destination": dest, "RW": True}
            for name, dest in db_storage(scenario, ns)
        ]
    if scenario == "swapped-volumes" and key in ("oceanbase", "database"):
        mounts[0]["Name"], mounts[1]["Name"] = mounts[1]["Name"], mounts[0]["Name"]
    db_env = [key + "=" + value for key, value in EXT_DB.items()]
    print(
        json.dumps(
            [
                {
                    "Id": key,
                    "Image": DB_ID,
                    "State": {"Running": True},
                    "Config": {"Labels": {owner: namespace, role: key}, "Env": db_env,
                               "Image": database_pin(scenario) if scenario == "pinned-db-image" or scenario.startswith("seekdb-") else "docker.io/oceanbase/oceanbase-ce:latest"},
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
            "datastoreBackend": "seekdb" if scenario.startswith("seekdb-") else "oceanbase",
            "blueprint": "(built-in)",
            "containers": {k: k for k in keys},
        },
    )
    values = {"SIGNOZ_METASTORE_DIR": str(root / "meta"), "OB_TENANT_PASSWORD": "current", "IMAGE_PULL": "always"}
    if scenario.startswith("seekdb-"):
        values.update(OB_BACKEND="seekdb", OB_USER="root")
    if scenario == "pinned-db-image":
        values["OB_IMAGE"] = database_pin(scenario)
    write(state / "vars.json", values)
    write(
        state / ".compose-state.json",
        {
            "namespace": ns,
            "state_dir": str(state),
            "managed": True,
            "backend": values.get("OB_BACKEND", "oceanbase"),
            "metadata_mounts": {"data-backend": str(root / "meta")},
            "volumes": {
                "runtime": "aivforge-runtime-" + ns,
                **{"database-data-" + str(i): name for i, (name, _) in enumerate(db_storage(scenario, ns))},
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
            OB_MANAGED="off", OB_HOST="wrong.example" if scenario == "external-stale" else "db.example",
            OB_HOST_PORT=EXT_DB["DB_PORT"], OB_USER=EXT_DB["DB_USER"], OB_TENANT_PASSWORD=EXT_DB["DB_PASSWORD"],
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
            "INGRESS_CONTROLLER": "managed" if scenario.startswith("managed-ingress-") else "existing",
            "INGRESS_HTTP_NODE_PORT": "30080",
            "INGRESS_HTTPS_NODE_PORT": "30443",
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
    if scenario.startswith("blueprint-"):
        custom = root / "original.yaml"
        mount = "type=bind,source=${SIGNOZ_METASTORE_DIR},target=/var/lib/signoz"
        target_mount = mount
        if scenario == "blueprint-readonly-meta":
            target_mount += ",readonly"
        if scenario == "blueprint-ro-alias":
            target_mount += ",ro"
        if scenario == "blueprint-new-source":
            (root / "NEW").mkdir()
            target_mount = mount.replace("${SIGNOZ_METASTORE_DIR}", str(root / "NEW"))
        if scenario == "blueprint-ambient-source":
            # The Compose product export drops this host key; Docker expands it.
            target_mount = mount.replace("${SIGNOZ_METASTORE_DIR}", "${AIV_CHECK_PROBE}" + str(root / "meta"))
        if os.environ.get("TEST_RELEASE_AIV"):
            subprocess.run([os.environ["TEST_RELEASE_AIV"], "gen", "-o", str(custom)], check=True, capture_output=True)
            source = custom.read_text().replace("SIGNOZ_METASTORE_DIR: ${STATE_DIR}/signoz-metastore", "SIGNOZ_METASTORE_DIR: " + str(root / "meta"))
            source = source.replace(mount, target_mount)
            if scenario in ("blueprint-new-db-volume", "blueprint-retained-volume"):
                name = "fresh-empty-volume" if scenario == "blueprint-new-db-volume" else "retained-private-data"
                source = source.replace("aivforge-ob-data-${NAMESPACE}:/root/ob", name + ":/root/ob")
            custom.write_text(source)
        else:
            write(custom, {"config": {"vars": {"SIGNOZ_METASTORE_DIR": str(root / "meta")}}, "components": [
                {"name": "signoz-ob", "mounts": [target_mount]}, {"name": "oceanbase", "image": "${OB_IMAGE}"}]})
        if scenario == "blueprint-db-component-image":
            source = custom.read_text()
            assert "${OB_IMAGE}" in source
            custom.write_text(source.replace("${OB_IMAGE}", "${OB_IMAGE}${COMPONENT}", 1))
        meta = json.loads((state / "meta.json").read_text())
        meta["blueprint"] = str(custom)
        write(state / "meta.json", meta)
        if scenario == "blueprint-config-only":
            values = json.loads((state / "vars.json").read_text())
            del values["SIGNOZ_METASTORE_DIR"]
            write(state / "vars.json", values)
        inputs[2] = str(custom)
    if scenario in EXT_DRIFT or scenario in ("external-custom-healthy", "external-component-host"):
        custom = root / "external.yaml"
        declared = dict(EXT_DB, DB_HOST="${OB_HOST}", DB_PASSWORD="${OB_TENANT_PASSWORD}")
        if scenario in EXT_DRIFT:
            field, value = EXT_DRIFT[scenario]
            declared[field] = value
        if scenario == "external-component-host":
            declared["DB_HOST"] = "${OB_HOST}${COMPONENT}"
        if os.environ.get("TEST_RELEASE_AIV"):
            subprocess.run([os.environ["TEST_RELEASE_AIV"], "gen", "-o", str(custom)], check=True, capture_output=True)
            source = custom.read_text()
            if scenario in EXT_DRIFT or scenario == "external-component-host":
                field = EXT_DRIFT[scenario][0] if scenario in EXT_DRIFT else "DB_HOST"
                line = next(line for line in source.splitlines() if line.startswith("      " + field + ": "))
                source = source.replace(line, "      " + field + ": " + json.dumps(declared[field]), 1)
            custom.write_text(source)
        else:
            write(custom, {"config": {"vars": {"SIGNOZ_METASTORE_DIR": str(root / "meta")}}, "components": [
                {"name": "signoz-ob", "mounts": ["type=bind,source=${SIGNOZ_METASTORE_DIR},target=/var/lib/signoz"]},
                {"name": "be", "env": declared}]})
        meta = json.loads((state / "meta.json").read_text())
        meta["blueprint"] = str(custom)
        write(state / "meta.json", meta)
        inputs[2] = str(custom)
    if scenario in ("blueprint-config-only", "external-custom-healthy"):
        # Exercise the Compose-only path on hosts without PyYAML.
        wrapper = bin_dir / "python3"
        wrapper.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + ' -S "$@"\n')
        wrapper.chmod(0o755)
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
            "AIV_CHECK_PROBE": "/different",
            "TEST_NS": ns,
            "TEST_MODE": mode,
            "TEST_CASE": scenario,
            "AIV_RELEASE_DIR": str(stage),
            "AIV_VAR_PUBLIC_HOST": "stale.example",
            "DOCKER_DEFAULT_PLATFORM": "",
        },
    )
    assert (result.returncode == 0) == success, (mode, scenario, result.stdout, result.stderr)
    calls = [json.loads(line) for line in (root / "calls").read_text().splitlines()]
    if scenario.startswith("external"):
        for secret in (EXT_DB["DB_PASSWORD"], EXT_DRIFT["external-target-password"][1]):
            assert secret not in result.stdout + result.stderr
        if scenario in EXT_DRIFT or scenario == "external-component-host":
            message = "original maintenance procedure" if scenario == "external-component-host" else "target backend external database connection"
            assert message in result.stderr, result.stderr
            assert not any(name == "aiv" and args[0] == "status" for name, args in calls)

    if scenario == "blueprint-db-component-image":
        assert "original maintenance procedure" in result.stderr, (result.stdout, result.stderr)
        assert not any(name == "aiv" and args[0] == "status" for name, args in calls)
    if scenario == "blueprint-new-source":
        assert "Upgrade stopped: target metastore bind differs from the running container" in result.stderr, (result.stdout,result.stderr)
        assert not any(name == "aiv" and args[0] == "status" for name, args in calls)
    if scenario in ("blueprint-config-only", "external-custom-healthy"):
        assert any(name == "docker" and "--no-interpolate" in args for name, args in calls)
    if scenario == "blueprint-ambient-source":
        assert "component or environment-dependent Docker template" in result.stderr
        assert not any(name == "aiv" and args[0] == "status" for name, args in calls)
    expected_error = {"blueprint-new-db-volume":"target database volume differs from the running database at /root/ob",
                      "seekdb-new-initializer-volume":"target database-initialize volume differs from the running database at /var/lib/seekdb",
                      "blueprint-readonly-meta":"target data-backend mount must be writable at /var/lib/signoz",
                      "blueprint-ro-alias":"custom Docker mount options"}.get(scenario)
    if expected_error:
        assert expected_error in result.stderr, (result.stdout, result.stderr)
        assert not any(name == "aiv" and args[0] == "status" for name, args in calls)
    for name, args in calls:
        if name == "aiv" and args[0] == "generate":
            assert not Path(args[args.index("--output") + 1]).exists(), "private render was retained"
    writes = [args for name, args in calls if name == "aiv" and args[0] in ("gauge", "cast")]
    assert [a[0] for a in writes] == (["gauge", "cast"] if success else []), (scenario, writes)
    if success:
        for args in writes:
            managed_db = mode != "kubernetes" and not scenario.startswith("external")
            overrides = [args[i + 1] for i, flag in enumerate(args) if flag == "--var"]
            assert [v for v in overrides if v.startswith("OB_IMAGE=")] == (["OB_IMAGE=" + database_pin(scenario)] if managed_db else [])
            if "upgrade-pins.args" in command:
                assert len(overrides) == 6 + int(managed_db) and "--vars-file" not in args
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
        ["missing-kube-state", "stale-origin", "wrong-tls-hosts", "managed-ingress-healthy",
         "managed-ingress-http-drift", "managed-ingress-https-drift", "managed-ingress-missing"]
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
    if mode == "docker":
        failures.extend(["blueprint-config-only", "blueprint-new-source", "blueprint-ambient-source",
                         "blueprint-readonly-meta", "blueprint-ro-alias", "blueprint-new-db-volume", "blueprint-retained-volume"])
    if mode == "docker":
        failures.append("blueprint-db-component-image")
    if mode == "compose":
        failures.append("stale-state")
    if mode != "kubernetes":
        failures.extend(["external-custom-healthy", *EXT_DRIFT])
        if mode == "docker":
            failures.append("external-component-host")
        failures.extend(["external-healthy", "external-stale", "pinned-db-image", "unresolved-db-image",
                         "ambiguous-db-image", "different-db-image", "db-platform-change", "candidate-db-image-change"])
    cases = ["healthy", "stale-overlay", "conflicting-alias", "missing-pin", "wrong-digest"] + failures
    if sys.argv[2:] == ["seekdb"]:
        cases = ["seekdb-healthy", "seekdb-new-initializer-volume"]
    for name in cases:
        with tempfile.TemporaryDirectory() as tmp:
            run(command, mode, Path(tmp).resolve(), name, name in ("healthy", "blueprint-config-only", "blueprint-retained-volume",
                                                                 "seekdb-healthy", "external-healthy", "external-custom-healthy",
                                                                 "managed-ingress-healthy", "pinned-db-image"))
