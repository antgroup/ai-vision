"""Fake Docker CLI for the `aiv upgrade` tests.

It keeps images and containers as JSON files next to this script and implements
only the commands an OceanBase CE deployment uses. Creating `fail` with a part
of a command line makes every matching command fail.
"""

import itertools
import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent
VALUE_FLAGS = {"--name", "--memory", "--ulimit", "--network", "--label", "--stop-timeout", "--stop-signal",
               "--entrypoint", "-p", "--mount", "-v", "-e"}  # fmt: skip


def path(name):
    return ROOT / "containers" / (name + ".json")


def load(name):
    for file in (ROOT / "containers").glob("*.json"):
        container = json.loads(file.read_text())
        if name in (file.stem, container["Id"]):
            return file, container
    sys.exit("Error response from daemon: No such container: " + name)


def images():
    return json.loads((ROOT / "images.json").read_text())


def image(ref):
    known = images()
    if ref in known:
        return known[ref]
    for candidate in known.values():
        if candidate["Id"] == ref:
            return candidate
    sys.exit("Error response from daemon: No such image: " + ref)


def run(args):
    flags = {}
    args = iter(args)
    for arg in args:
        if arg in VALUE_FLAGS:
            flags.setdefault(arg, []).append(next(args))
        elif arg != "-d":
            break
    selected, command = image(arg), list(args)
    config = selected["Config"]
    name, network = flags["--name"][0], flags["--network"][0]
    env = dict(row.split("=", 1) for row in itertools.chain(config["Env"], flags.get("-e", [])))
    ports, mounts = {}, []
    for port in flags.get("-p", []):
        ip, host, target = port.rsplit(":", 2)
        ports.setdefault(target + "/tcp", []).append({"HostIp": ip, "HostPort": host})
    for volume in flags.get("-v", []):
        source, target = volume.rsplit(":", 1)
        mounts.append({"Type": "volume", "Name": source, "Source": "/volumes/" + source, "Destination": target, "RW": True})
    for mount in flags.get("--mount", []):
        fields = dict(field.partition("=")[::2] for field in mount.split(","))
        mounts.append({"Type": "bind", "Source": fields["source"], "Destination": fields["target"], "RW": "readonly" not in fields})
    if path(name).exists():
        sys.exit("Conflict. The container name is already in use")
    now = time.time_ns()
    path(name).write_text(json.dumps({
        "Id": f"{now:064x}",
        "Image": selected["Id"],
        "Config": {
            "Env": [key + "=" + value for key, value in env.items()],
            "Entrypoint": flags.get("--entrypoint", config["Entrypoint"]),
            "Cmd": command or config["Cmd"],
            "Labels": dict(row.split("=", 1) for row in flags["--label"]),
        },
        "HostConfig": {"NetworkMode": network, "PortBindings": ports},
        "NetworkSettings": {"Networks": {network: {}}},
        "Mounts": mounts,
        "State": {"Status": "running", "Running": True, "ExitCode": 0, "OOMKilled": False, "StartedAt": str(now)},
    }))  # fmt: skip


def inspect(args):
    _, container = load(args[-1])
    if "--format" not in args:
        print(json.dumps([container]))
        return
    template = args[args.index("--format") + 1]
    if template == "{{.Id}}":
        print(container["Id"])
    elif template == '{"ID":{{json .Id}},"State":{{json .State}}}':
        print(json.dumps({"ID": container["Id"], "State": container["State"]}))
    elif "Labels" in template:
        print(container["Config"]["Labels"].get(template.split('"')[1], ""))
    else:
        raise AssertionError(template)


def main(args):
    line = " ".join(args)
    with (ROOT / "calls").open("a") as calls:
        calls.write(line + "\n")
    fail = ROOT / "fail"
    if fail.exists() and fail.read_text() in line:
        sys.exit("Error response from daemon: injected failure")
    match args:
        case ["run", *rest]:
            run(rest)
        case ["image", "inspect", ref]:
            print(json.dumps([image(ref)]))
        case ["inspect", *rest] | ["container", "inspect", *rest]:
            inspect(rest)
        case ["container", "ls", *_]:
            wanted = args[-1].removeprefix("name=")
            print("\n".join(file.stem for file in (ROOT / "containers").glob("*.json") if wanted in file.stem))
        case ["volume", "inspect", name]:
            if name not in (ROOT / "volumes").read_text().split():
                sys.exit("Error response from daemon: get " + name + ": no such volume")
            print(json.dumps([{"Name": name, "Labels": None}]))
        case ["volume", "create", name]:
            with (ROOT / "volumes").open("a") as volumes:
                volumes.write(name + "\n")
        case ["network", "inspect" | "create", _]:
            pass
        case ["kill", "--signal", _, name] | ["stop", "--time", _, name]:
            file, container = load(name)
            container["State"].update(Status="exited", Running=False)
            file.write_text(json.dumps(container))
        case ["rm", "-f", name]:
            load(name)[0].unlink()
        case ["exec", *_]:
            _, container = load(args[3] if args[1] == "-w" else args[1])
            if not container["State"]["Running"]:
                sys.exit("container is not running")
            if "--print-org" in line:
                print("org-1")
        case ["logs", *_]:
            pass
        case ["pull", ref]:
            image(ref)
        case _:
            raise AssertionError(args)


main(sys.argv[1:])
