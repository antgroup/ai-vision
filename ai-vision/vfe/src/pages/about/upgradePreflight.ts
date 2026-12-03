// Run on the original deployment host before invoking any CLI lifecycle command.
// The probes inspect selected fields and never print saved vars or container env.
const dockerPreflight = String.raw`import json, os, pathlib, re, subprocess, sys, tempfile, textwrap

mode, workdir, ns, database, blueprint, cli, *config = sys.argv[1:]
backend = "seekdb" if database == "seekdb" else "oceanbase"

def require(ok, message):
    if not ok:
        raise SystemExit("Upgrade stopped: " + message)

def saved(name):
    return json.loads((state / name).read_text())

def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()

def inspect(kind, name):
    result = json.loads(docker(kind, "inspect", name))
    require(len(result) == 1, "ambiguous Docker resource")
    return result[0]

require(ns not in ("", ".", "..") and "/" not in ns, "invalid namespace")
state = (pathlib.Path(workdir) / ns / "state").resolve()
require((state / "vars.json").is_file(), "restore the original CLI settings in " + str(state))
values = saved("vars.json")
require(isinstance(values, dict), "restore the saved CLI settings")
if mode == "docker":
    meta = saved("meta.json")
    require(meta.get("namespace") == ns and meta.get("datastoreBackend") == backend, "namespace or datastore differs")
    original = meta.get("blueprint", "")
    require((original == "(built-in)" and not blueprint) or (blueprint and pathlib.Path(original).is_absolute()
            and pathlib.Path(original).resolve() == pathlib.Path(blueprint).resolve()), "use the original blueprint")
    names = meta["containers"]
    roles = {"frontend":"fe", "backend":"be", "diagnosis":"agentlens", "ingest-gateway":"antcollector-gw", "data-backend":"signoz-ob"}
    managed = "oceanbase" in names
    configured = values.get("DATABASE_MANAGED", values.get("OB_MANAGED"))
    if configured is not None or not blueprint:
        expected_managed = str(configured).strip().lower() not in ("false", "0", "no", "off")
        require(managed == expected_managed, "database ownership disagrees with saved settings")
    owner, service = "aivision.forge.namespace", "aivision.forge.component"
else:
    identity = saved(".compose-state.json")
    require(identity.get("namespace") == ns and pathlib.Path(identity["state_dir"]).resolve() == state and identity.get("backend") == backend, "restore the original Compose identity")
    pointer = saved(".compose-cli.json")
    bundle = pathlib.Path(pointer["bundle"]).resolve()
    require(pointer.get("schema") == 1 and pointer.get("status") == "ready" and bundle.parent == state / "compose/bundles"
            and (bundle / "compose.yaml").is_file(), "restore the last ready CLI-managed Compose bundle")
    sidecar = json.loads((bundle / ".cli-vars.json").read_text())
    require(sidecar.get("schema") == 1 and sidecar.get("namespace") == ns and pathlib.Path(sidecar["state_dir"]).resolve() == state
            and sidecar.get("vars") == values, "saved Compose settings disagree with the last deployment bundle")
    roles = {k:k for k in ("frontend","backend","diagnosis","ingest-gateway","data-backend")}
    managed = identity["managed"]
    require(isinstance(managed, bool), "unknown database ownership")
    owner, service = "com.docker.compose.project", "com.docker.compose.service"
    expected_meta = identity["metadata_mounts"]["data-backend"]
if managed:
    roles["database"] = "oceanbase" if mode == "docker" else "database"

resources = {}
for role, key in roles.items():
    if mode == "docker":
        name = names[key]
    else:
        matches = docker("ps", "-aq", "--filter", "label=" + owner + "=" + ns, "--filter", "label=" + service + "=" + key).splitlines()
        require(len(matches) == 1, "missing or ambiguous service " + role)
        name = matches[0]
    obj = inspect("container", name)
    labels = obj["Config"].get("Labels") or {}
    require(obj.get("Id") and labels.get(owner) == ns and labels.get(service) == key, "wrong owner for " + role)
    resources[role] = obj

db_fields = ("DB_ENGINE", "DB_NAME", "DB_HOST", "DB_PORT", "DB_USER", "DB_PASSWORD")
provider_key = "SIGNOZ_TELEMETRYSTORE_PROVIDER"
dsn_key = "SIGNOZ_TELEMETRYSTORE_OCEANBASE_DSN"
prefix_key = "SIGNOZ_TELEMETRYSTORE_OCEANBASE_TABLE__PREFIX"
store_fields = (provider_key, dsn_key, prefix_key, "STORAGE")

def connection_env(rows, fields, rendered=False, defaults=()):
    # Docker overrides image env by exact name. SigNoz then folds the suffix of
    # SIGNOZ_ keys to lowercase, making differently cased duplicates ambiguous.
    selected = {}
    def key(name):
        return name.upper() if name.startswith("SIGNOZ_") else name
    for source, unescape in ((defaults, False), (rows, rendered)):
        seen = set()
        for name, value in source:
            if key(name) not in fields:
                continue
            require(name not in seen and isinstance(value, str), "verify the ambiguous database connection settings")
            seen.add(name)
            if unescape:
                require("$" not in value.replace("$$", ""), "use the original maintenance procedure for an unresolved connection setting")
                value = value.replace("$$", "$")
            selected[name] = value
    result = {key(name): value for name, value in selected.items()}
    require(len(result) == len(selected), "verify the ambiguous database connection settings")
    return result

def container_env(config):
    for row in config.get("Env") or []:
        name, sep, value = row.partition("=")
        if sep:
            yield name, value

def telemetry_store(env):
    # The published SigNoz gives the historical STORAGE variable precedence.
    provider = env.get("STORAGE") or env.get(provider_key)
    require(provider == "oceanbase" and env.get(dsn_key),
            "use the original maintenance procedure to verify the SigNoz telemetry-store provider and connection")
    return provider, env[dsn_key], env.get(prefix_key, "signoz")

def verify_signoz_command(entrypoint, command):
    require(entrypoint == ["/app/signoz"] and command == ["server"],
            "use the original maintenance procedure for a custom SigNoz entrypoint, command or configuration file")

require(resources["data-backend"]["State"]["Running"], "start or verify the original running SigNoz container")
current_signoz = resources["data-backend"]["Config"]
verify_signoz_command(current_signoz.get("Entrypoint"), current_signoz.get("Cmd"))
live_store = telemetry_store(connection_env(container_env(current_signoz), store_fields))
if not managed:
    live = connection_env(container_env(resources["backend"]["Config"]), db_fields)
    require(all(live.get(key) for key in db_fields), "verify the running backend database environment")
    if mode == "compose":
        db = identity["database"]
        expected_db = (db["OB_HOST"], db["OB_HOST_PORT"], db["OB_USER"])
    else:
        db_host = values.get("DATABASE_HOST", values.get("OB_HOST"))
        db_port = values.get("DATABASE_HOST_PORT", values.get("OB_HOST_PORT", None if blueprint else "2881"))
        db_user = values.get("DATABASE_USER", values.get("OB_USER"))
        if not db_user and not blueprint:
            db_user = "root" if backend == "seekdb" else "root@" + values.get("OB_TENANT", "aivision")
        expected_db = (db_host, db_port, db_user)
    require(all(expected_db) and expected_db == tuple(live.get(k) for k in ("DB_HOST", "DB_PORT", "DB_USER")),
            "restore and verify the running external database connection before upgrading")
    require(values.get("OB_TENANT_PASSWORD") and values["OB_TENANT_PASSWORD"] == live.get("DB_PASSWORD"),
            "restore the current external database credential on this host")

# Bind the override to the running image ID. Looking up the old tag could
# select a newer image after a pull, including when IMAGE_PULL=always.
def platform(value):
    return {"linux/arm64": "linux/arm64/v8", "linux/amd64": "linux/amd64/v1"}.get(value, value)

def image_platform(image):
    return image["Os"] + "/" + image["Architecture"] + ("/" + image["Variant"] if image.get("Variant") else "")

default_platform = os.environ.get("DOCKER_DEFAULT_PLATFORM") or docker("version", "--format", "{{.Server.Os}}/{{.Server.Arch}}")
db_pin = ""
if managed:
    db = resources["database"]
    image_id, original = db["Image"], db["Config"]["Image"]
    require(db["State"]["Running"] and re.fullmatch(r"sha256:[0-9a-f]{64}", image_id), "identify the running database image")

    def repository(ref):
        path, _, name = ref.split("@", 1)[0].rpartition("/")
        repo = (path + "/" if path else "") + name.split(":")[0]
        for prefix in ("docker.io/", "index.docker.io/"):
            if repo.startswith(prefix):
                repo = repo[len(prefix):]
        return repo if "/" in repo else "library/" + repo

    if "@" in original:
        candidates = [original]
    else:
        image = inspect("image", image_id)
        candidates = sorted({ref for ref in image.get("RepoDigests") or [] if repository(ref) == repository(original)})
    require(len(candidates) == 1 and re.fullmatch(r"[a-z0-9][a-zA-Z0-9._/:-]*@sha256:[0-9a-f]{64}", candidates[0]),
            "establish one immutable digest from the running database image's repository")
    db_pin = candidates[0]
    pinned = inspect("image", db_pin)
    require(pinned.get("Id") == image_id, "the database digest does not resolve to the running image")
    running_platform = image_platform(pinned)
    require(platform(default_platform) == platform(running_platform), "the target Docker platform differs from the running database image")

def mount(role, destination):
    matches = [m for m in resources[role]["Mounts"] if m.get("Destination") == destination]
    require(len(matches) == 1, "missing persistent mount " + destination)
    return matches[0]

def release_image_config(image, target_platform):
    require(isinstance(target_platform, str) and re.fullmatch(r"[a-z0-9_.-]+/[a-z0-9_.-]+(?:/[a-z0-9_.-]+)?", target_platform),
            "verify the target data-backend platform")
    def cached():
        # The first form works on older Engines. An index can contain multiple
        # local variants on newer Engines, so request the specific one if needed.
        for selection in ([], ["--platform", target_platform]):
            run = subprocess.run(["docker", "image", "inspect", *selection, image],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            if run.returncode:
                return None
            images = json.loads(run.stdout)
            if len(images) == 1 and platform(image_platform(images[0])) == platform(target_platform):
                return images[0].get("Config")
    config = cached()
    if config is None:
        print("Caching the verified data-backend image to inspect its telemetry-store settings.", file=sys.stderr)
        run = subprocess.run(["docker", "pull", "--platform", target_platform, image],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        require(run.returncode == 0, "cache the prepared data-backend image on this host and retry: docker pull --platform " + target_platform + " " + image)
        config = cached()
    require(isinstance(config, dict), "verify the prepared data-backend image for the deployment platform")
    return config

def render_target(overrides):
    # "generate" uses the target CLI's blueprint, saved namespace vars and final overrides.
    # Files may contain credentials. Keep them private and discard them after reading.
    with tempfile.TemporaryDirectory(prefix="aiv-upgrade-render-") as folder:
        args = [cli, "generate", "--target", "compose", "--namespace", ns, "--workdir", workdir, "--output", folder]
        if blueprint:
            args.extend(["--file", blueprint])
        run = subprocess.run(args + overrides, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        require(run.returncode == 0, "the target CLI could not render the selected blueprint and settings")
        file = pathlib.Path(folder) / "compose.yaml"
        # Compare the literal private export before Compose interpolation or re-escaping.
        model = read_blueprint(file)
        services = model.get("services", {})
        def target_environment(role, fields, defaults=()):
            env = services.get(role, {}).get("environment", {})
            require(isinstance(env, dict), "verify the target database environment")
            return connection_env(env.items(), fields, rendered=True, defaults=defaults)

        signoz = services.get("data-backend", {})
        image = json.loads((pathlib.Path(cli).parent / "release-manifest.json").read_bytes())["images"]["signoz-ob"]
        require(signoz.get("image") == image, "verify the target data-backend image against the prepared release")
        require(not signoz.get("env_file"), "use the original maintenance procedure for a SigNoz environment file")
        defaults = release_image_config(image, signoz.get("platform") or default_platform)
        # Overriding an entrypoint also clears the image command unless one is supplied.
        entrypoint = signoz.get("entrypoint", defaults.get("Entrypoint"))
        command = signoz.get("command", None if "entrypoint" in signoz else defaults.get("Cmd"))
        verify_signoz_command(entrypoint, command)
        require(telemetry_store(target_environment("data-backend", store_fields, container_env(defaults))) == live_store,
                "target SigNoz telemetry-store connection differs from the running one")
        if not managed:
            target = target_environment("backend", db_fields)
            for key in db_fields:
                require(target.get(key) == live[key],
                        "the target backend external database connection differs from the running one (" + key + ")")
        # Compose config normalizes the target service model without a running daemon.
        version = subprocess.run(["docker", "compose", "version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if version.returncode == 0:
            compose = subprocess.run(["docker", "compose", "--env-file", os.devnull, "--file", str(file),
                                      "--profile", "*", "config", "--format", "json"],
                                     env={k:v for k,v in os.environ.items() if not k.startswith("COMPOSE_")},
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            require(compose.returncode == 0, "Docker Compose could not resolve the private target render")
            return json.loads(compose.stdout)
        # Standalone Docker hosts can read the same private product export using PyYAML.
        require("x-aivision" in model, "use the original maintenance procedure for a non-product blueprint")
        for entry in model["services"].values():
            entry["image"] = entry.get("image", "").replace("$$", "$")
        for volume in model.get("volumes", {}).values():
            if volume and "name" in volume:
                volume["name"] = volume["name"].replace("$$", "$")
        for role in ("data-backend", "database", "database-initialize"):
            if role not in model["services"]:
                continue
            entry = model["services"][role]
            mounts = []
            for spec in entry.get("volumes", []):
                parts = spec.split(":") if isinstance(spec, str) else []
                require(len(parts) in (2, 3) and (len(parts) == 2 or parts[2] in ("ro", "rw")),
                        "ambiguous mount in the target product render")
                source, target = (v.replace("$$", "$") for v in parts[:2])
                mounts.append({"source":source, "target":target, "type":"volume" if source in model.get("volumes", {}) else "bind",
                               "read_only":len(parts) == 3 and parts[2] == "ro"})
            entry["volumes"] = mounts
        return model

def read_blueprint(path):
    source = pathlib.Path(path).read_text()
    try:
        import yaml
    except ImportError:
        # A Compose extension preserves the original YAML structure.
        with tempfile.TemporaryDirectory(prefix="aiv-upgrade-blueprint-") as folder:
            file = pathlib.Path(folder) / "compose.yaml"
            file.write_text("name: aivprobe\nservices: {}\nx-blueprint:\n" + textwrap.indent(source, "  "))
            run = subprocess.run(["docker", "compose", "--env-file", os.devnull, "--file", str(file), "config",
                                  "--no-interpolate", "--format", "json"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 env={k:v for k,v in os.environ.items() if not k.startswith("COMPOSE_")})
            require(run.returncode == 0, "reading the original blueprint requires Docker Compose v2 or Python PyYAML")
            return json.loads(run.stdout)["x-blueprint"]
    try:
        return yaml.safe_load(source)
    except yaml.YAMLError:
        raise SystemExit("Upgrade stopped: could not read the original deployment blueprint")

original_bp = read_blueprint(blueprint) if mode == "docker" and blueprint else None
if original_bp is not None:
    # Docker expands component and host variables that the product Compose export omits.
    common = set(original_bp.get("config", {}).get("vars", {})) | set(values) | {
        "NAMESPACE", "SOURCE_ROOT", "WORKDIR", "STATE_DIR", "LOG_DIR", "ARTIFACT_DIR", "OB_IMAGE", "DATABASE_IMAGE"}
    common -= {"COMPONENT", "COMPONENT_KIND", "COMPONENT_REPO", "COMPONENT_DIR", "CONTAINER_NAME"}
    def require_global_template(value):
        token = re.compile(r"\$\{([A-Za-z_][A-Za-z_0-9]*)\}")
        require(isinstance(value, str) and "$" not in token.sub("", value) and set(token.findall(value)) <= common,
                "use the original maintenance procedure for a component or environment-dependent Docker template")
    signoz = [item for item in original_bp["components"] if item.get("name") == "signoz-ob"]
    require(len(signoz) == 1, "identify the data-backend component in the original blueprint")
    def check_storage_templates(component):
        for spec in component.get("volumes", []) + component.get("mounts", []):
            require_global_template(spec)
        # The product export projects source, destination and readonly. Docker also
        # accepts options such as ro and volume-subpath that it cannot represent.
        for spec in component.get("mounts", []):
            require(all(field.partition("=")[0] in ("type", "src", "source", "dst", "target", "destination", "readonly")
                        for field in spec.split(",")), "use the original maintenance procedure for custom Docker mount options")
    check_storage_templates(signoz[0])

    def environment_templates(component, fields):
        declared = component.get("env", {})
        require(isinstance(declared, dict) and all(isinstance(k, str) and "$" not in k for k in declared),
                "use the original maintenance procedure for dynamically named Docker environment keys")
        selected = connection_env(((k, str(v)) for k, v in declared.items()), fields)
        for value in selected.values():
            require_global_template(value)
        return selected

    # The Docker runtime reads envFile and component-local expansions. Product
    # Compose omits envFile and expands values with global variables alone.
    require(not signoz[0].get("envFile"), "use the original maintenance procedure for a SigNoz environment file")
    require_global_template(signoz[0].get("image"))
    verify_signoz_command(signoz[0].get("entrypoint") or ["/app/signoz"], signoz[0].get("command") or ["server"])
    declared_store = environment_templates(signoz[0], store_fields)
    require(dsn_key in declared_store and (provider_key in declared_store or "STORAGE" in declared_store),
            "use the original maintenance procedure for telemetry-store settings inherited from an image")

    if managed:
        entries = [c for c in original_bp["components"] if c.get("name") == "oceanbase"]
        require(len(entries) == 1, "identify the original database blueprint component")
        require_global_template(entries[0].get("image"))
        check_storage_templates(entries[0])
    else:
        entries = [c for c in original_bp["components"] if c.get("name") == "be"]
        require(len(entries) == 1, "identify the original backend blueprint component")
        declared = environment_templates(entries[0], db_fields)
        require(all(key in declared for key in db_fields),
                "use the original maintenance procedure for database settings inherited from an env file or image")

candidate = render_target(config + (["--var", "OB_IMAGE=" + db_pin] if db_pin else []))
services = candidate["services"]
require(("database" in services) == managed, "target database ownership differs from the running deployment")
if managed:
    for role in (["database", "database-initialize"] if database == "seekdb" else ["database"]):
        service = services.get(role, {})
        require(service.get("image") == db_pin and platform(service.get("platform") or default_platform) == platform(running_platform),
                "the target " + role + " service will not use the running database image and platform")
require("data-backend" in services, "could not identify the target data-backend service")
def target_mount(role, destination, kind):
    matches = [m for m in services[role].get("volumes", []) if m.get("target") == destination]
    require(len(matches) == 1 and matches[0].get("type") == kind, "target " + role + " requires one " + kind + " at " + destination)
    require(matches[0].get("read_only", False) is False, "target " + role + " mount must be writable at " + destination)
    return matches[0]

source = pathlib.Path(target_mount("data-backend", "/var/lib/signoz", "bind")["source"])
metastore = mount("data-backend", "/var/lib/signoz")
require(metastore.get("RW") is True, "running metastore mount must be writable")
require(source.is_absolute() and source.is_dir() and metastore["Type"] == "bind" and
        pathlib.Path(metastore["Source"]).resolve() == source.resolve(), "target metastore bind differs from the running container")
if mode == "compose":
    require(pathlib.Path(expected_meta).resolve() == source.resolve(), "target metastore bind differs from the saved Compose project")

if mode == "compose":
    runtime = mount("diagnosis", "/run/aivision")
    name = identity["volumes"]["runtime"]
    require(runtime["Type"] == "volume" and runtime["Name"] == name and inspect("volume", name)["Name"] == name, "runtime volume differs from saved storage")
if managed:
    expected = ([("/var/lib/seekdb", "aivforge-seekdb-data-")] if database == "seekdb" else
                [("/root/ob", "aivforge-ob-data-"), ("/root/.obd/cluster", "aivforge-ob-config-")])
    for index, (destination, prefix) in enumerate(expected):
        actual = mount("database", destination)
        name = actual.get("Name")
        require(actual["Type"] == "volume" and name and actual.get("RW") is True, "running database requires a writable named volume at " + destination)
        if mode == "compose" or not blueprint:
            expected_name = prefix + ns if mode == "docker" else identity["volumes"].get("database-data-" + str(index))
            require(name == expected_name, "unexpected database volume at " + destination)
        for role in (["database", "database-initialize"] if database == "seekdb" else ["database"]):
            planned = target_mount(role, destination, "volume")
            resource = candidate.get("volumes", {}).get(planned.get("source")) or {}
            require(resource.get("name") == name and not (planned.get("volume") or {}).get("subpath"),
                    "target " + role + " volume differs from the running database at " + destination)
        require(inspect("volume", name)["Name"] == name, "missing database volume")
print("Verified existing " + ns + " containers and persistent storage.", file=sys.stderr)
print(db_pin)`

const kubernetesPreflight = String.raw`import hashlib, ipaddress, json, pathlib, subprocess, sys

context, ns = sys.argv[1:]
def require(ok, reason):
    if not ok:
        raise SystemExit("Upgrade stopped: " + reason)

def get(kind, name, cluster=False):
    args = ["kubectl", "--context", context]
    if not cluster:
        args += ["--namespace", ns]
    return json.loads(subprocess.check_output(args + ["get", kind, name, "-o", "json"]))

uid = get("namespace", "kube-system", True)["metadata"]["uid"]
require(uid and "/" not in ns and ns not in ("", ".", ".."), "invalid cluster or namespace")
cluster_key = hashlib.sha256(uid.encode()).hexdigest()[:32]
path = pathlib.Path.home() / ".aivision/deploy/kubernetes" / cluster_key / ns / "config.json"
require(path.is_file(), "restore the original cluster and namespace config.json on this host")
v = json.loads(path.read_text())
fields = ("PUBLIC_SCHEME", "PUBLIC_HOST", "PUBLIC_PORT", "INGRESS_CLASS", "INGRESS_CONTROLLER", "INGRESS_TLS_SECRET", "OB_IMAGE", "STORAGE_CLASS")
require(isinstance(v, dict) and all(k in v for k in fields), "incomplete saved Kubernetes settings")
host = v["PUBLIC_HOST"]
try:
    address = ipaddress.ip_address(host)
    origin_host = "[" + host + "]" if address.version == 6 else host
    ingress_host = ""
except ValueError:
    origin_host = ingress_host = host
origin = v["PUBLIC_SCHEME"] + "://" + origin_host + ":" + v["PUBLIC_PORT"]
require(get("configmap", "aivision-backend")["data"]["SITE_URL"] == origin, "public origin differs from saved settings")
ingress = get("ingress", "aivision")["spec"]
tls = [(t.get("secretName"), t.get("hosts")) for t in ingress.get("tls") or []]
require(ingress["ingressClassName"] == v["INGRESS_CLASS"] and ingress["rules"][0].get("host", "") == ingress_host
        and tls == ([(v["INGRESS_TLS_SECRET"], [ingress_host])] if v["PUBLIC_SCHEME"] == "https" else []), "ingress or TLS differs from saved settings")
require(v["INGRESS_CONTROLLER"] in ("managed", "existing"), "unknown ingress controller mode")
if v["INGRESS_CONTROLLER"] == "managed":
    service = get("service", "aivision-ingress")["spec"]
    expected = {"web": (80, int(v["INGRESS_HTTP_NODE_PORT"])), "websecure": (443, int(v["INGRESS_HTTPS_NODE_PORT"]))}
    ports = service.get("ports") or []
    require(service.get("type") == "NodePort" and len(ports) == len(expected)
            and all(port.get("protocol", "TCP") == "TCP" for port in ports)
            and {p["name"]: (p["port"], p.get("nodePort")) for p in ports} == expected,
            "managed ingress NodePorts differ from saved settings; reconcile the live HTTP and HTTPS ports before upgrading")
pvc = get("pvc", "signoz-metastore")
require(pvc["status"]["phase"] == "Bound" and pvc["spec"]["volumeName"] and pvc["spec"]["storageClassName"] == v["STORAGE_CLASS"], "metastore PVC binding or storage class differs")
require(get("obcluster", "oceanbase")["spec"]["observer"]["image"] == v["OB_IMAGE"], "database image differs")
print("Verified original local configuration, public origin, ingress, database image and bound metastore PVC.")`

// Validate the actual override file before giving it to either generation of CLI.
// Prepared YAML is a flat six-line scalar map emitted by aiv, not arbitrary user YAML.
const releasePinsCheck = String.raw`import base64, json, pathlib, re, sys
root, tag, version, filename, separator = sys.argv[1:]
root = pathlib.Path(root)
manifest = json.loads((root / "release-manifest.json").read_bytes())
if (manifest.get("source_repository"), manifest.get("release_tag"), manifest.get("product_version")) != ("antgroup/ai-vision", tag, version):
    raise SystemExit("Upgrade stopped: wrong prepared release manifest")
keys = {"FE_IMAGE":"aivision-fe", "BE_IMAGE":"aivision-be", "AGENTLENS_IMAGE":"agentlens", "GATEWAY_IMAGE":"antcollector-gw", "SIGNOZ_IMAGE":"signoz-ob"}
ident = "AIVISION_RELEASE_MANIFEST_BASE64"
pins = {}
for row in (root / filename).read_text().splitlines():
    key, sep, value = row.partition(separator)
    if not sep or key in pins or (key not in keys and key != ident):
        raise SystemExit("Upgrade stopped: expected only six release pins")
    pins[key] = value.strip()
if set(pins) != set(keys) | {ident}:
    raise SystemExit("Upgrade stopped: incomplete release pins")
for key, image in keys.items():
    if pins[key] != manifest["images"][image] or not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", pins[key]):
        raise SystemExit("Upgrade stopped: image differs from verified manifest")
if json.loads(base64.b64decode(pins[ident], validate=True)) != manifest:
    raise SystemExit("Upgrade stopped: embedded manifest differs from verified manifest")`

export function askValue(variable: string) {
  return `read -r -p '${variable}: ' ${variable}`
}

export function castCommands(
  mode: "docker" | "compose" | "kubernetes",
  version: string,
  legacy: boolean,
  database: string,
  tag = "v" + version
) {
  const cluster = mode === "kubernetes"
  const selectors = cluster
    ? '--context "${AIV_CONTEXT:?}" --namespace "${AIV_NAMESPACE:?}"'
    : '--namespace "${AIV_NAMESPACE:?}" --workdir "${AIV_WORKDIR:?}"'
  const setup = [
    "(",
    "set +x",
    "set -e",
    ...[cluster ? "AIV_CONTEXT" : "AIV_WORKDIR", "AIV_NAMESPACE"].map(askValue),
    `selectors=(--target ${mode} ${selectors})`,
  ]
  if (!cluster)
    setup.push(
      askValue("AIV_BLUEPRINT"),
      '[[ "$AIV_WORKDIR" == /* && -d "$AIV_WORKDIR" ]] || { echo "Use the absolute original workdir." >&2; exit 1; }',
      'if [[ -n "$AIV_BLUEPRINT" ]]; then',
      '  [[ "$AIV_BLUEPRINT" == /* && -f "$AIV_BLUEPRINT" ]] || { echo "Use the absolute original blueprint path." >&2; exit 1; }',
      '  selectors+=(--file "$AIV_BLUEPRINT")',
      "else",
      '  clean_dir="$(mktemp -d)"',
      `  trap 'rmdir "$clean_dir"' EXIT`,
      '  cd "$clean_dir"',
      "fi"
    )
  return [
    ...setup,
    `while IFS= read -r key; do unset "$key"; done < <(compgen -e | awk '/^AIV_VAR_/')`,
    'cli="${AIV_RELEASE_DIR:?}/aiv"',
    `python3 - "$AIV_RELEASE_DIR" '${tag}' '${version}' ${legacy ? "upgrade-pins.args '='" : "upgrade.vars.yaml ':'"} <<'PY'`,
    releasePinsCheck,
    "PY",
    ...(legacy
      ? [
          "config=()",
          'pins="$AIV_RELEASE_DIR/upgrade-pins.args"',
          '[[ -s "$pins" ]] || exit 1',
          'while IFS= read -r pin; do config+=(--var "$pin"); done < "$pins"',
        ]
      : ['config=(--vars-file "$AIV_RELEASE_DIR/upgrade.vars.yaml")']),
    `test "$("$cli" --version)" = 'aiv ${version}' || exit 1`,
    ...(cluster
      ? [
          `python3 - "$AIV_CONTEXT" "$AIV_NAMESPACE" <<'PY'`,
          kubernetesPreflight,
          "PY",
        ]
      : [
          "check_existing_stack() {",
          `python3 - ${mode} "$AIV_WORKDIR" "$AIV_NAMESPACE" ${database} "$AIV_BLUEPRINT" "$cli" "\${config[@]}" <<'PY'`,
          dockerPreflight,
          "PY",
          "}",
          'db_pin="$(check_existing_stack)"',
          'if [[ -n "$db_pin" ]]; then config+=(--var "OB_IMAGE=$db_pin"); fi',
        ]),
    '"$cli" status "${selectors[@]}" || exit 1',
    'printf "%s\\n" "Verify that the selected resources and persistent storage belong to the existing installation."',
    "if ! read -r -p 'AIV_CONFIRM_EXISTING_NAMESPACE (blank to stop): ' AIV_CONFIRM_EXISTING_NAMESPACE ||",
    '   [[ "$AIV_CONFIRM_EXISTING_NAMESPACE" != "$AIV_NAMESPACE" ]]; then',
    '  printf "%s\\n" "Upgrade stopped. Confirm the original deployment namespace before continuing." >&2',
    "  exit 1",
    "fi",
    '"$cli" gauge "${selectors[@]}" "${config[@]}" &&',
    '"$cli" cast "${selectors[@]}" "${config[@]}" &&',
    '"$cli" status "${selectors[@]}"',
    ")",
  ].join("\n")
}
