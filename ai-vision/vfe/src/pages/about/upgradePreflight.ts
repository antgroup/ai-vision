// Run on the original deployment host before invoking any CLI lifecycle command.
// The probes inspect selected fields and never print saved vars or container env.
const dockerPreflight = String.raw`import json, pathlib, subprocess, sys

mode, workdir, ns, database, blueprint = sys.argv[1:]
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
    expected_meta = values.get("DATA_BACKEND_METASTORE_DIR", values.get("SIGNOZ_METASTORE_DIR", str(state / "signoz-metastore")))
    expected_meta = expected_meta.replace("$" + "{STATE_DIR}", str(state))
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

if not managed:
    live = dict(row.split("=", 1) for row in resources["backend"]["Config"]["Env"] if "=" in row)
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

def mount(role, destination):
    matches = [m for m in resources[role]["Mounts"] if m.get("Destination") == destination]
    require(len(matches) == 1, "missing persistent mount " + destination)
    return matches[0]

metastore = mount("data-backend", "/var/lib/signoz")
require(metastore["Type"] == "bind" and pathlib.Path(expected_meta).is_absolute() and pathlib.Path(expected_meta).is_dir()
        and pathlib.Path(metastore["Source"]).resolve() == pathlib.Path(expected_meta).resolve(), "metastore bind differs from original storage")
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
        require(actual["Type"] == "volume" and name, "database mount is not a named volume")
        expected_name = prefix + ns if mode == "docker" else identity["volumes"].get("database-data-" + str(index))
        require(name == expected_name, "unexpected database volume at " + destination)
        require(inspect("volume", name)["Name"] == name, "missing database volume")
print("Verified existing " + ns + " containers and persistent storage.")`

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
          `python3 - ${mode} "$AIV_WORKDIR" "$AIV_NAMESPACE" ${database} "$AIV_BLUEPRINT" <<'PY'`,
          dockerPreflight,
          "PY",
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
