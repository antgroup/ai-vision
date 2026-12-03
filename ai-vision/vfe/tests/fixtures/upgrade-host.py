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
APP_DRIFT = {
    "managed-target-host": ("DB_HOST", "changed.example"),
    "managed-target-password": ("DB_PASSWORD", "changed-secret"),
    "managed-target-name": ("DB_NAME", "other_db"),
    "seekdb-target-host": ("DB_HOST", "changed.example"),
    "external-target-host": ("DB_HOST", "changed.example"),
    "external-target-password": ("DB_PASSWORD", "changed-secret"),
    "external-target-name": ("DB_NAME", "other_db"),
}


STORE_PROVIDER = "SIGNOZ_TELEMETRYSTORE_PROVIDER"
STORE_DSN = "SIGNOZ_TELEMETRYSTORE_OCEANBASE_DSN"
STORE_PREFIX = "SIGNOZ_TELEMETRYSTORE_OCEANBASE_TABLE__PREFIX"
KUBE_PASSWORD = "fake-private-tenant-password"
OTHER_STORE = "reader:fixture-only-secret@tcp(other.example:2881)/signoz"
APP_IMAGE = "registry.example/aivision-be@sha256:" + "a" * 64
STORE_IMAGE = "registry.example/signoz-ob@sha256:" + "a" * 64

def application_environment(scenario, target=False):
    values = dict(EXT_DB)
    if not scenario.startswith("external"):
        values.update(DB_HOST="oceanbase", DB_PASSWORD="current",
                      DB_USER="root" if scenario.startswith("seekdb-") else "root@aivision")
    if target and scenario in APP_DRIFT:
        key, value = APP_DRIFT[scenario]
        values[key] = value
    return values


def telemetry_environment(scenario, target=False):
    user = "root" if scenario.startswith("seekdb-") else "root@aivision"
    host, password = ("db.example", EXT_DB["DB_PASSWORD"]) if scenario.startswith("external") else ("oceanbase", "current")
    env = {STORE_PROVIDER: "oceanbase", STORE_DSN: f"{user}:{password}@tcp({host}:2881)/signoz?charset=utf8mb4"}
    if target and scenario.endswith("telemetry-dsn"):
        env[STORE_DSN] = OTHER_STORE
    if target and scenario == "blueprint-telemetry-alias-drift":
        env["STORAGE"] = "clickhouse"
    if target and scenario == "blueprint-telemetry-prefix-drift":
        env[STORE_PREFIX] = "newstore"
    if not target and scenario == "telemetry-alias-healthy":
        env["STORAGE"] = env.pop(STORE_PROVIDER)
        env["SIGNOZ_telemetrystore_oceanbase_dsn"] = env.pop(STORE_DSN)
    return env

def signoz_blueprint(mount):
    return {"name":"signoz-ob", "mounts":[mount], "image":"${SIGNOZ_IMAGE}",
            "env":{STORE_PROVIDER:"oceanbase", STORE_DSN:"${OCEANBASE_DSN}"}}


def database_pin(scenario):
    image = "seekdb" if scenario.startswith("seekdb-") else "oceanbase-ce"
    return "oceanbase/" + image + "@sha256:" + "d" * 64


def db_storage(scenario, ns):
    if scenario.startswith("seekdb-"):
        return [("aivforge-seekdb-data-" + ns, "/var/lib/seekdb")]
    name = "retained-private-data" if scenario == "blueprint-retained-volume" else "aivforge-ob-data-" + ns
    return [(name, "/root/ob"), ("aivforge-ob-config-" + ns, "/root/.obd/cluster")]


def exercise_frozen_inputs(root, args):
    # Change the original input files when status returns to the confirmation
    # prompt, then again after gauge. Both lifecycle commands must see the
    # initial inputs, including when the selected path is a retained snapshot.
    source = Path(os.environ["TEST_SOURCE"])
    state = root / "work" / os.environ["TEST_NS"] / "state"
    kit = root / "release"
    saved = state / "vars.json"
    checked, initial = root / "checked-blueprint", root / "checked-vars"
    if args[0] == "status" and not checked.exists():
        checked.write_bytes(source.read_bytes())
        initial.write_bytes(saved.read_bytes())
        source.chmod(0o600)
        source.write_text("changed after preflight: [\n")
        saved.write_text('{"AIV_FIXTURE_CHANGE":"after confirmation"}')
        (kit / "upgrade.vars.yaml").write_text("different settings\n")
        (kit / "upgrade-pins.args").write_text("different settings\n")
        (kit / "aiv").write_text("#!/bin/sh\nexit 88\n")
    if args[0] not in ("gauge", "cast"):
        return
    assert "--reset-vars" in args
    bp = Path(args[args.index("--file") + 1])
    config = Path(args[args.index("--vars-file") + 1])
    assert bp != source and bp.read_bytes() == checked.read_bytes()
    assert json.loads(config.read_text()) == json.loads(initial.read_text())
    assert sum(pin.startswith("FE_IMAGE=registry.example/") for pin in args) == 1
    assert Path.cwd() == root and config.parent.stat().st_mode & 0o777 == 0o700
    assert bp.stat().st_mode & 0o777 == 0o400
    if os.environ.get("TEST_RELEASE_AIV"):
        # Re-render the exact --file/--workdir/vars supplied to the recorded
        # lifecycle operations with the released executable after each edit.
        with tempfile.TemporaryDirectory() as directory:
            flags = args[1:].copy()
            flags[flags.index("--target")+1] = "compose"
            subprocess.run([os.environ["TEST_RELEASE_AIV"], "generate", *flags, "--output", directory], check=True, capture_output=True)
            model = subprocess.check_output([os.environ["TEST_RELEASE_COMPOSE"], "compose", "--file",
                    str(Path(directory)/"compose.yaml"), "--profile", "*", "config", "--format", "json"])
            mounts = json.loads(model)["services"]["data-backend"]["volumes"]
            assert any(m["target"] == "/var/lib/signoz" and m["source"] == str(root/"meta") for m in mounts)
    if args[0] == "gauge":
        if os.environ.get("TEST_FAIL_GAUGE"):
            sys.exit(47)
        source.write_text("changed between gauge and cast: [\n")
        saved.write_text('{"AIV_FIXTURE_CHANGE":"after gauge"}')
    else:
        meta = state / "meta.json"
        identity = json.loads(meta.read_text())
        identity["blueprint"] = str(bp)
        meta.write_text(json.dumps(identity))


def recording_tool():
    name = Path(sys.argv[0]).name
    args = sys.argv[1:]
    root = Path(os.environ["TEST_HOST"])
    scenario = os.environ["TEST_CASE"]
    with (root / "calls").open("a") as log:
        print(json.dumps([name, args]), file=log)
    if name == "docker" and args == ["context", "show"]:
        print("other" if (root / "default-changed").exists() else "default")
        return
    if name == "docker" and args == ["info", "--format", "{{.ID}}"]:
        if scenario == "docker-context-host":
            print("fixture-private-endpoint: access denied", file=sys.stderr)
            sys.exit(1)
        print("engine-b" if (root / "engine-changed").exists() else "engine-a")
        return
    if scenario.startswith("docker-context-"):
        context, host = os.getenv("DOCKER_CONTEXT"), os.getenv("DOCKER_HOST")
        if scenario == "docker-context-host":
            assert not context and host == "unix:///fixture-private-endpoint"
        elif scenario == "docker-context-explicit":
            assert context == "default" and host == "unix:///fixture-private-endpoint"
        else:
            effective = context or ("other" if (root / "default-changed").exists() else "default")
            assert effective == "default"
        if name == "aiv" and args[0] == "status":
            (root / "default-changed").touch()
        if name == "aiv" and args[0] == "gauge" and scenario == "docker-context-engine-drift":
            (root / "engine-changed").touch()
    if name == "aiv":
        if scenario == "blueprint-frozen-inputs":
            exercise_frozen_inputs(root, args)
        if scenario == "healthy" and os.environ["TEST_MODE"] in ("compose", "kubernetes"):
            stamp = root / "checked-settings"
            source = (next((root/".aivision/deploy/kubernetes").glob("*/*/config.json")) if os.environ["TEST_MODE"] == "kubernetes"
                      else root/"work"/os.environ["TEST_NS"]/"state/vars.json")
            if args[0] == "status" and not stamp.exists():
                stamp.write_bytes(source.read_bytes())
                source.write_text('{"changed":"after confirmation"}')
            if args[0] in ("gauge", "cast"):
                assert "--reset-vars" in args
                assert json.loads(Path(args[args.index("--vars-file")+1]).read_text()) == json.loads(stamp.read_text())
                if args[0] == "gauge":
                    source.write_text('{"changed":"after gauge"}')
        if args == ["--version"]:
            print("aiv 0.6.1")
        if args[0] == "gen":
            if os.environ.get("TEST_RELEASE_AIV"):
                sys.exit(subprocess.run([os.environ["TEST_RELEASE_AIV"], *args]).returncode)
            Path(args[args.index("-o") + 1]).write_text(json.dumps({
                "components": [{"name":name} for name in ("signoz-ob", "oceanbase", "be")]}))
        if args[0] == "generate":
            if os.environ.get("TEST_RELEASE_AIV"):
                sys.exit(subprocess.run([os.environ["TEST_RELEASE_AIV"], *args]).returncode)
            output = Path(args[args.index("--output") + 1])
            source = root / "meta"
            if scenario.startswith("blueprint-"):
                assert Path(args[args.index("--file") + 1]) != root / "original.yaml"
            if scenario == "blueprint-new-source":
                source = root / "NEW"
            services = {"data-backend":{"volumes":[{"type":"bind", "source":str(source), "target":"/var/lib/signoz"}]}}
            telemetry = telemetry_environment(scenario, target=True)
            services["data-backend"].update(image=STORE_IMAGE, environment={k:v.replace("$", "$$") for k,v in telemetry.items()})
            if not scenario.startswith("external"):
                assert "OB_IMAGE=" + database_pin(scenario) in args
                services["database"] = {"image": "oceanbase/oceanbase-ce:latest" if scenario=="candidate-db-image-change" else database_pin(scenario)}
            connection = application_environment(scenario, target=True)
            services["backend"] = {"image":APP_IMAGE, "environment": {k:v.replace("$", "$$") for k,v in connection.items()}}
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
        if "config" in args:
            assert "--minify" in args and "--flatten" in args and "--raw" in args
            ctx = args[args.index("--context") + 1]
            auth = {"auth-provider":{"name":"oidc"}} if scenario == "managed-ingress-healthy" else {"exec":{"command":"cloud-login"}}
            if scenario == "healthy":
                auth = {"exec":{"command":"./plugins/cloud-login"}}
            print(json.dumps({"kind":"Config", "current-context":ctx, "contexts":[{"name":ctx,"context":{"cluster":"cluster","user":"user"}}],
                              "clusters":[{"name":"cluster","cluster":{"server":"https://cluster.example"}}],
                              "users":[{"name":"user","user":auth}]}))
            return
        frozen_auth = json.loads(Path(os.environ["KUBECONFIG"]).read_text())["users"][0]["user"]
        if scenario == "healthy":
            assert frozen_auth["exec"]["command"] == str(root/"credentials/plugins/cloud-login")
        elif scenario == "managed-ingress-healthy":
            assert frozen_auth["auth-provider"]["name"] == "oidc"
        else:
            assert frozen_auth["exec"]["command"] == "cloud-login"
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
        if resource == "deployment":
            target = args[args.index("get") + 2]
            if target == "aivision-ingress":
                assert scenario.startswith("managed-ingress-")
                containers = [{"name":"traefik","image":"live/ingress:working"}]
            else:
                assert target == "signoz-ob"
                env = [{"name":STORE_PROVIDER,"value":"oceanbase"}]
                if scenario == "kube-telemetry-env-override":
                    env.append({"name":STORE_DSN,"value":OTHER_STORE})
                source = "redirected" if scenario == "kube-telemetry-source" else "aivision-signoz"
                old_image = STORE_IMAGE.replace("a" * 64, "b" * 64)
                current_image = old_image if scenario in ("kube-image-history-healthy", "kube-image-unrecorded") else STORE_IMAGE
                if scenario == "kube-image-custom":
                    current_image = "private.example/redirected:custom"
                containers = [{"name":"signoz-ob","image":current_image,"env":env,"envFrom":[{"secretRef":{"name":source}}]}]
            objects[resource] = {"spec":{"template":{"spec":{"containers":containers}}}}
        if resource == "configmap" and scenario in ("kube-image-history-healthy", "kube-image-mirror-healthy", "kube-image-record-drift"):
            old_image = (STORE_IMAGE.replace("registry.example/", "mirror.example/") if scenario == "kube-image-mirror-healthy"
                         else STORE_IMAGE.replace("a" * 64, "b" * 64))
            manifest = {"source_repository":"antgroup/ai-vision","images":{"signoz-ob":old_image}}
            objects[resource]["data"]["AIVISION_RELEASE_MANIFEST_BASE64"] = base64.b64encode(json.dumps(manifest).encode()).decode()
        if resource == "secret":
            target = args[args.index("get") + 2]
            assert target in ("aivision-signoz","aivision-secrets")
            dsn = "root@aivision:" + KUBE_PASSWORD + "@tcp(oceanbase:2881)/signoz?charset=utf8mb4"
            fields = {"OB_TENANT_PASSWORD":KUBE_PASSWORD} if target == "aivision-secrets" else {
                STORE_DSN: OTHER_STORE if scenario == "kube-telemetry-dsn" else dsn,
                "SIGNOZ_INGEST_INTERNAL_KEY":"synthetic-key",
            }
            if target == "aivision-signoz" and scenario == "kube-telemetry-prefix":
                fields[STORE_PREFIX] = "alternate_tables"
            if target == "aivision-signoz" and scenario == "kube-telemetry-secret-denied":
                sys.exit(1)
            objects[resource] = {"data":{k:base64.b64encode(v.encode()).decode() for k,v in fields.items()}}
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
    if args[0] == "pull":
        assert args[:3] == ["pull", "--platform", "linux/amd64"] and key in (STORE_IMAGE, APP_IMAGE)
        assert scenario == "telemetry-image-cache"
        (root / ("cached-backend" if key == APP_IMAGE else "cached-image")).touch()
        return
    if args[:2] == ["image", "inspect"] and key == APP_IMAGE:
        if scenario == "telemetry-image-cache" and not (root / "cached-backend").exists():
            sys.exit(1)
        env = ["DJANGO_SETTINGS_MODULE=private.settings"] if scenario == "managed-settings-module" else []
        print(json.dumps([{"Os":"linux", "Architecture":"amd64",
                           "Config":{"Entrypoint":["/usr/local/bin/docker-entrypoint.sh"], "Env":env}}]))
        return
    if args[:2] == ["image", "inspect"] and key == STORE_IMAGE:
        if scenario == "telemetry-image-cache" and not (root / "cached-image").exists():
            sys.exit(1)
        env = ["STORAGE=clickhouse"] if scenario == "telemetry-image-provider" else []
        cmd = ["server", "--config", "/private.yaml"] if scenario == "telemetry-image-command" else ["server"]
        # On an image index the default inspect can still select a different local variant.
        arch = "arm64" if scenario == "telemetry-image-cache" and "--platform" not in args else "amd64"
        print(json.dumps([{"Os":"linux", "Architecture":arch, "Config":{"Entrypoint":["/app/signoz"], "Cmd":cmd, "Env":env}}]))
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
    signoz = key in ("signoz-ob", "data-backend")
    environment = telemetry_environment(scenario) if signoz else application_environment(scenario)
    db_env = [k + "=" + value for k, value in environment.items()]
    print(
        json.dumps(
            [
                {
                    "Id": key,
                    "Image": DB_ID,
                    "State": {"Running": True},
                    "Config": {"Labels": {owner: namespace, role: key}, "Env": db_env, "Entrypoint":["/app/signoz" if signoz else "/usr/local/bin/docker-entrypoint.sh"], "Cmd":["server"] if signoz else None,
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
            "INGRESS_IMAGE": "saved/ingress:stale" if scenario == "managed-ingress-image-drift" else "live/ingress:working",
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
            write(custom, {"config": {"vars": {"SIGNOZ_METASTORE_DIR": str(root / "meta"), "OCEANBASE_DSN": "", "SIGNOZ_IMAGE": "", "BE_IMAGE": ""}}, "components": [
                signoz_blueprint(target_mount), {"name": "oceanbase", "image": "${OB_IMAGE}"},
                {"name":"be", "image":"${BE_IMAGE}", "env":application_environment(scenario)}]})
        if scenario == "blueprint-db-component-image":
            source = custom.read_text()
            assert "${OB_IMAGE}" in source
            custom.write_text(source.replace("${OB_IMAGE}", "${OB_IMAGE}${COMPONENT}", 1))
        if scenario == "blueprint-external-hook":
            if os.environ.get("TEST_RELEASE_AIV"):
                custom.write_text(custom.read_text().replace("    preStart:", "    envFile: deployment.env\n    preStart:", 1))
            else:
                model = json.loads(custom.read_text())
                model["components"][-1]["envFile"] = "deployment.env"
                write(custom, model)
        meta = json.loads((state / "meta.json").read_text())
        meta["blueprint"] = str(custom)
        write(state / "meta.json", meta)
        if scenario == "blueprint-config-only":
            values = json.loads((state / "vars.json").read_text())
            del values["SIGNOZ_METASTORE_DIR"]
            write(state / "vars.json", values)
        inputs[2] = str(custom)
    if scenario in APP_DRIFT or scenario in ("external-custom-healthy", "external-component-host", "external-telemetry-dsn"):
        custom = root / "application.yaml"
        declared = application_environment(scenario)
        declared["DB_PASSWORD"] = "${OB_TENANT_PASSWORD}"
        if scenario in APP_DRIFT:
            field, value = APP_DRIFT[scenario]
            declared[field] = value
        if scenario == "external-component-host":
            declared["DB_HOST"] = "${OB_HOST}${COMPONENT}"
        if os.environ.get("TEST_RELEASE_AIV"):
            subprocess.run([os.environ["TEST_RELEASE_AIV"], "gen", "-o", str(custom)], check=True, capture_output=True)
            source = custom.read_text()
            if scenario in APP_DRIFT or scenario == "external-component-host":
                field = APP_DRIFT[scenario][0] if scenario in APP_DRIFT else "DB_HOST"
                line = next(line for line in source.splitlines() if line.startswith("      " + field + ": "))
                source = source.replace(line, "      " + field + ": " + json.dumps(declared[field]), 1)
            custom.write_text(source)
        else:
            write(custom, {"config": {"vars": {"SIGNOZ_METASTORE_DIR": str(root / "meta"), "OCEANBASE_DSN": "", "SIGNOZ_IMAGE": "", "BE_IMAGE": ""}}, "components": [
                signoz_blueprint("type=bind,source=${SIGNOZ_METASTORE_DIR},target=/var/lib/signoz"),
                {"name": "be", "image":"${BE_IMAGE}", "env": declared}, {"name":"oceanbase", "image":"${OB_IMAGE}"}]})
        meta = json.loads((state / "meta.json").read_text())
        meta["blueprint"] = str(custom)
        write(state / "meta.json", meta)
        inputs[2] = str(custom)
    if scenario.startswith("blueprint-telemetry-") or scenario == "external-telemetry-dsn":
        if os.environ.get("TEST_RELEASE_AIV"):
            source = custom.read_text()
            line = "      " + STORE_DSN + ": ${OCEANBASE_DSN}"
            assert source.count(line) == 1
            replacement = line
            if scenario.endswith("telemetry-dsn"):
                replacement = "      " + STORE_DSN + ": " + OTHER_STORE
            elif scenario in ("blueprint-telemetry-alias-drift", "blueprint-telemetry-prefix-drift"):
                key = "STORAGE" if scenario == "blueprint-telemetry-alias-drift" else STORE_PREFIX
                replacement += "\n      " + key + ": " + telemetry_environment(scenario, target=True)[key]
            elif scenario == "blueprint-telemetry-template":
                replacement += "${COMPONENT}"
            else:
                # The Docker runtime would read this alias; the product exporter omits envFile.
                env_file = root / "signoz.env"
                env_file.write_text("STORAGE=clickhouse\n")
                source = source.replace("  - name: signoz-ob\n", "  - name: signoz-ob\n    envFile: " + str(env_file) + "\n")
            custom.write_text(source.replace(line, replacement))
        else:
            bp = json.loads(custom.read_text())
            component = next(c for c in bp["components"] if c["name"] == "signoz-ob")
            if scenario.endswith("telemetry-dsn"):
                component["env"][STORE_DSN] = OTHER_STORE
            elif scenario in ("blueprint-telemetry-alias-drift", "blueprint-telemetry-prefix-drift"):
                key = "STORAGE" if scenario == "blueprint-telemetry-alias-drift" else STORE_PREFIX
                component["env"][key] = telemetry_environment(scenario, target=True)[key]
            elif scenario == "blueprint-telemetry-template":
                component["env"][STORE_DSN] += "${COMPONENT}"
            else:
                component["envFile"] = "signoz.env"
            write(custom, bp)
    if scenario in ("blueprint-config-only", "external-custom-healthy"):
        # Exercise the Compose-only path on hosts without PyYAML.
        wrapper = bin_dir / "python3"
        wrapper.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + ' -S "$@"\n')
        wrapper.chmod(0o755)
    env = {
            **os.environ,
            "PATH": str(bin_dir) + ":" + os.environ["PATH"],
            "HOME": str(root),
            "TEST_HOST": str(root),
            "AIV_CHECK_PROBE": "/different",
            "TEST_NS": ns,
            "TEST_MODE": mode,
            "TEST_CASE": scenario,
            "AIV_RELEASE_DIR": "release",
            "AIV_VAR_PUBLIC_HOST": "stale.example",
            "DOCKER_DEFAULT_PLATFORM": "",
        }
    if scenario.startswith("docker-context-"):
        env.pop("DOCKER_CONTEXT", None)
        env.pop("DOCKER_HOST", None)
        if scenario in ("docker-context-explicit", "docker-context-host"):
            env["DOCKER_HOST"] = "unix:///fixture-private-endpoint"
        if scenario == "docker-context-explicit":
            env["DOCKER_CONTEXT"] = "default"
    if mode == "kubernetes":
        kube_source = root / "credentials/config"
        kube_source.parent.mkdir()
        kube_source.touch()
        env["KUBECONFIG"] = str(kube_source)
    def invoke(lines):
        return subprocess.run(["bash", "-c", command], input="\n".join(lines) + "\n",
                              text=True, cwd=root, capture_output=True, env=env)
    if scenario == "blueprint-frozen-inputs":
        original = root / "original.yaml"
        files = [original, state / "vars.json", stage / "aiv", stage / "upgrade.vars.yaml", stage / "upgrade-pins.args"]
        pristine = {p:p.read_bytes() for p in files}
        # A relative release directory must be resolved before cwd changes.
        env["AIV_RELEASE_DIR"] = "release"
        successes = []
        for use in ("fail", "resume", "original", "original", "snapshot"):
            source = failed_snapshot if use == "resume" else successes[-1] if use == "snapshot" else original
            env["TEST_SOURCE"] = str(source)
            env["TEST_FAIL_GAUGE"] = "yes" if use == "fail" else ""
            inputs[2] = str(source)
            if use == "resume":
                assert not original.exists()
            result = invoke(inputs)
            identity = Path(json.loads((state / "meta.json").read_text())["blueprint"])
            printed = next(row.split(": ",1)[1] for row in result.stdout.splitlines()
                           if row.startswith("Verified deployment blueprint for this and future upgrades: "))
            target = Path(printed)
            assert target != source and target.read_bytes() == pristine[original]
            if use == "fail":
                assert result.returncode != 0 and identity == original
                failed_snapshot = target
            else:
                assert result.returncode == 0 and identity == target, result.stderr
                successes.append(target)
            # Simulate an independently edited or missing original before retry.
            for file,content in pristine.items():
                if file == original and use == "fail":
                    original.unlink()
                else:
                    file.write_bytes(content)
            if source != original:
                source.write_bytes(pristine[original])
                source.chmod(0o400)
            (root / "checked-blueprint").unlink()
        assert successes[1] == successes[2] == failed_snapshot and successes[3] == successes[0]
        assert len(list((state / "upgrade-blueprints").glob("*/blueprint.yaml"))) == 2
        assert len([1 for name,args in map(json.loads,(root/"calls").read_text().splitlines()) if name == "aiv" and args[0] == "cast"]) == 4
        return
    result = invoke(inputs)
    assert (result.returncode == 0) == success, (mode, scenario, result.stdout, result.stderr)
    calls = [json.loads(line) for line in (root / "calls").read_text().splitlines()]
    if "telemetry" in scenario and mode != "kubernetes":
        assert "fixture-only-secret" not in result.stdout + result.stderr
        for field, value in telemetry_environment(scenario).items():
            if field.upper() == STORE_DSN:
                assert value not in result.stdout + result.stderr
        if not success:
            expected = {"telemetry-image-provider": "SigNoz telemetry-store provider and connection",
                        "telemetry-image-command": "custom SigNoz entrypoint, command or configuration file",
                        "blueprint-telemetry-envfile": "SigNoz environment file",
                        "blueprint-telemetry-template": "environment-dependent Docker template",
                        "blueprint-telemetry-alias-drift": "SigNoz telemetry-store provider and connection"}.get(
                           scenario, "target SigNoz telemetry-store connection differs from the running one")
            assert expected in result.stderr, (scenario, result.stderr)
            assert not any(name == "aiv" and args[0] == "status" for name, args in calls)
    pulls = [args for name, args in calls if name == "docker" and args[0] == "pull"]
    expected_images = [STORE_IMAGE, APP_IMAGE] if scenario == "telemetry-image-cache" else []
    assert pulls == [["pull", "--platform", "linux/amd64", image] for image in expected_images]
    if scenario.startswith("external") or scenario in APP_DRIFT:
        for secret in (EXT_DB["DB_PASSWORD"], APP_DRIFT["managed-target-password"][1]):
            assert secret not in result.stdout + result.stderr
        if scenario in APP_DRIFT or scenario == "external-component-host":
            message = ("original maintenance procedure" if scenario == "external-component-host" else
                       "target application database connection differs from the running one (" + APP_DRIFT[scenario][0] + ")")
            assert message in result.stderr, (scenario, result.stderr)
            assert not any(name == "aiv" and args[0] == "status" for name, args in calls)
    if scenario == "managed-settings-module":
        assert "custom Django settings module" in result.stderr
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
    if mode == "kubernetes":
        for private_value in (KUBE_PASSWORD, OTHER_STORE):
            assert private_value not in result.stdout + result.stderr
            assert base64.b64encode(private_value.encode()).decode() not in result.stdout + result.stderr
        assert all("get" in args or ("config" in args and "view" in args) for name, args in calls if name == "kubectl")
        if not success and (scenario.startswith(("kube-telemetry-", "kube-image-")) or scenario == "managed-ingress-image-drift"):
            assert not any(name == "aiv" and args[0] == "status" for name,args in calls)
        if scenario.startswith("kube-image-") and not success:
            assert "verify the running Kubernetes SigNoz image against its original release" in result.stderr
    expected_writes = ["gauge", "cast"] if success else []
    if scenario.startswith("docker-context-"):
        captures = sum(name == "docker" and args == ["context", "show"] for name, args in calls)
        assert captures == int(scenario not in ("docker-context-explicit", "docker-context-host"))
        assert "fixture-private-endpoint" not in result.stdout + result.stderr
        if scenario == "docker-context-engine-drift":
            assert "reconnect to the original Docker engine" in result.stderr
            expected_writes = ["gauge"]
    assert [a[0] for a in writes] == expected_writes, (scenario, writes)
    if success:
        for args in writes:
            managed_db = mode != "kubernetes" and not scenario.startswith("external")
            overrides = [args[i + 1] for i, flag in enumerate(args) if flag == "--var"]
            assert [v for v in overrides if v.startswith("OB_IMAGE=")] == (["OB_IMAGE=" + database_pin(scenario)] if managed_db else [])
            assert "--reset-vars" in args and len(overrides) == 6 + int(managed_db)
            saved = Path(args[args.index("--vars-file") + 1])
            assert saved.name == "saved.json" and not saved.parent.exists()



def check_install(commands):
    helper = (Path(__file__).resolve().parents[4] / "aivision-cli/internal/cli/install-prepared-cli.sh").read_text()
    for flow in ("legacy", "prepared"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stage, permanent, shadow = root / "stage", root / "bin", root / "shadow"
            for folder in (stage, permanent, shadow):
                folder.mkdir()
            destination, other = permanent / "aiv", shadow / "aiv"
            old = b"#!/bin/sh\necho 'aiv 0.6.0'\n"
            new = b"#!/bin/sh\necho 'aiv 0.6.1'\n"

            def binary(path, code):
                path.write_bytes(code)
                path.chmod(0o755)

            def kit(code):
                binary(stage / "aiv", code)
                (stage / "install-prepared-cli.sh").write_text(
                    helper.replace("@SHA256@", hashlib.sha256(code).hexdigest()).replace("@VERSION@", "0.6.1")
                )

            def run(block, dirs, target=destination, prelude="", **variables):
                return subprocess.run(
                    ["bash", "-c", prelude + "\n" + commands[block]], input=str(target) + "\n", text=True,
                    cwd=permanent, capture_output=True, env={**os.environ, **variables, "AIV_RELEASE_DIR": str(stage),
                    "PATH": os.pathsep.join([*(str(d) for d in dirs), os.environ["PATH"]])},
                )

            def backups():
                return [*stage.glob("aiv.previous.*"), *permanent.glob(".aiv-install.*/previous-aiv")]

            kit(new)
            binary(destination, old)
            os.link(destination, other)
            assert run(flow, [shadow, permanent]).returncode != 0
            assert other.samefile(destination) and destination.read_bytes() == old and not backups()
            assert run(flow, [stage], stage / "aiv").returncode != 0
            other.unlink()
            assert run(flow, [shadow]).returncode != 0 and destination.read_bytes() == old
            function = "function aiv() { echo 'aiv 0.6.1'; }"
            alias = "shopt -s expand_aliases\nalias aiv='echo aiv 0.6.1'"
            for override in (function, alias):
                assert run(flow, [permanent], prelude=override).returncode != 0
                assert run("fresh", [permanent], prelude=override).returncode != 0
                assert destination.read_bytes() == old and not backups()

            via = root / "bin-alias"
            via.symlink_to(permanent, target_is_directory=True)
            os.link(destination, other)
            assert run(flow, [via, shadow], prelude="hash -p " + shlex.quote(str(other)) + " aiv").returncode == 0
            assert destination.read_bytes() == new and any(p.read_bytes() == old for p in backups())
            assert other.read_bytes() == old
            assert run("fresh", [via]).returncode == 0
            assert run("fresh", [Path(".")]).returncode == 0
            other.unlink()
            os.link(destination, other)
            assert run("fresh", [shadow, via]).returncode != 0  # Same version and inode, different winning entry.
            destination.unlink()
            destination.symlink_to(other)
            assert run(flow, [permanent]).returncode != 0 and destination.is_symlink()
            destination.unlink()
            assert run(flow, [permanent, shadow]).returncode == 0  # New preferred entry ahead of the old command.
            assert run("fresh", [permanent, shadow]).returncode == 0
            other.unlink()

            # A different command takes precedence after staging; restore the old executable.
            binary(destination, old)
            kit(b'#!/bin/sh\nif [ ! -e "$TEST_SHADOW" ]; then ln -s /usr/bin/false "$TEST_SHADOW"; fi\necho "aiv 0.6.1"\n')
            failure = run(flow, [shadow, permanent], TEST_SHADOW=str(other))
            assert failure.returncode != 0 and "reverted" in failure.stderr.lower(), (flow, failure.stderr)
            assert other.exists() and destination.read_bytes() == old
            destination.unlink()
            other.unlink()
            failure = run(flow, [shadow, permanent], TEST_SHADOW=str(other))
            assert failure.returncode != 0 and not destination.exists()

            binary(destination, old)
            kit(b'#!/bin/sh\nif [ "$0" = "$TEST_TARGET" ]; then kill -TERM "$PPID"; fi\necho "aiv 0.6.1"\n')
            interrupted = run(flow, [permanent], TEST_TARGET=str(destination))
            assert interrupted.returncode != 0 and destination.read_bytes() == old, (flow, interrupted.stderr)


if Path(sys.argv[0]).name in ("docker", "kubectl", "aiv"):
    recording_tool()
elif sys.argv[1] == "install":
    check_install(json.load(sys.stdin))
else:
    mode = sys.argv[1]
    command = sys.stdin.read()
    failures = (
        ["missing-kube-state", "stale-origin", "wrong-tls-hosts", "managed-ingress-healthy",
         "managed-ingress-http-drift", "managed-ingress-https-drift", "managed-ingress-missing", "managed-ingress-image-drift",
         "kube-telemetry-dsn", "kube-telemetry-env-override", "kube-telemetry-source", "kube-telemetry-prefix", "kube-telemetry-secret-denied",
         "kube-image-history-healthy", "kube-image-mirror-healthy", "kube-image-unrecorded", "kube-image-record-drift", "kube-image-custom"]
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
                         "blueprint-readonly-meta", "blueprint-ro-alias", "blueprint-new-db-volume", "blueprint-retained-volume",
                         "blueprint-external-hook"])
    if mode == "docker":
        failures.extend(["blueprint-db-component-image", "blueprint-telemetry-envfile", "blueprint-telemetry-template"])
    if mode == "compose":
        failures.append("stale-state")
    if mode != "kubernetes":
        failures.extend(["docker-context-switch", "docker-context-host", "docker-context-explicit", "docker-context-engine-drift"])
        failures.extend(["external-custom-healthy", "managed-settings-module", *(k for k in APP_DRIFT if not k.startswith("seekdb-")), "external-telemetry-dsn", "blueprint-telemetry-dsn",
                         "telemetry-alias-healthy", "blueprint-telemetry-alias-drift", "blueprint-telemetry-prefix-drift",
                         "telemetry-image-cache", "telemetry-image-provider", "telemetry-image-command"])
        if mode == "docker":
            failures.append("external-component-host")
        failures.extend(["external-healthy", "external-stale", "pinned-db-image", "unresolved-db-image",
                         "ambiguous-db-image", "different-db-image", "db-platform-change", "candidate-db-image-change"])
    cases = ["healthy", "stale-overlay", "conflicting-alias", "missing-pin", "wrong-digest"] + failures
    if sys.argv[2:] == ["inputs"]:
        cases = ["blueprint-frozen-inputs"]
    if sys.argv[2:] == ["seekdb"]:
        cases = ["seekdb-healthy", "seekdb-target-host", "seekdb-new-initializer-volume"]
    for name in cases:
        with tempfile.TemporaryDirectory() as tmp:
            run(command, mode, Path(tmp).resolve(), name, name in ("docker-context-switch", "docker-context-host", "docker-context-explicit",
                                                                 "healthy", "blueprint-config-only", "blueprint-retained-volume",
                                                                 "seekdb-healthy", "external-healthy", "external-custom-healthy",
                                                                 "managed-ingress-healthy", "kube-image-history-healthy", "kube-image-mirror-healthy", "pinned-db-image", "telemetry-alias-healthy", "telemetry-image-cache"))
