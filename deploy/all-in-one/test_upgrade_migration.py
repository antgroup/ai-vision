"""Stop the database migration at every Docker command. No test needs a running Docker daemon."""

import base64
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from copy import deepcopy
import gzip
from io import StringIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import build
import build_candidate
from test_personal_smoke import installer as aio
from test_upgrade import NAME, PLATFORM, SOURCE, TARGET, container


OLD_IMAGE, NEW_IMAGE = "sha256:" + "d" * 64, "sha256:" + "e" * 64
RECORD = {"pylibseekdb": "x", "server": "y", "databases": {
    schema: {"rows": {"definition": "a", "rows": 2, "content": "b", "next_id": 3}} for schema in aio.DATABASES}}


class Killed(BaseException):
    """The host stopped or the installer was killed. No handler in the installer may run."""


class Docker:
    """Containers, volumes and networks, with one interruption before or after a chosen change."""

    CHANGES = {("rename",), ("start",), ("stop",), ("create",), ("run",), ("container", "rm"), ("volume", "create"),
               ("volume", "rm"), ("network", "create"), ("network", "rm")}

    def __init__(self, volume):
        source = container(NAME, volume)
        source["Id"], source["Image"] = SOURCE, OLD_IMAGE
        self.containers = {NAME: source}
        self.networks = {NAME + "-network": {aio.OWNER: NAME}}
        self.volumes = {volume: {aio.OWNER: NAME, aio.RELEASE: "v0.8.1"}}
        self.contents = {volume: "original"}
        self.helpers, self.changes, self.stop_at, self.stop_with = [], 0, None, None

    def interrupt(self, change, error):
        self.changes, self.stop_at, self.stop_with = 0, change, error

    def at(self, moment):
        if self.stop_at == (self.changes, moment):
            self.stop_at = None
            raise self.stop_with

    def __call__(self, _, *command, timeout=None):
        change = next((key for key in self.CHANGES if command[:len(key)] == key), None)
        if not change:
            return self.read(command)
        self.at("before")
        result = getattr(self, "_".join(change))(list(command[len(change):]))
        self.at("after")
        self.changes += 1
        return result

    def find(self, reference):
        return next((item for name, item in self.containers.items() if reference in (name, item["Id"])), None)

    def users(self, volume):
        return [item for item in self.containers.values() if any(m["Name"] == volume for m in item["Mounts"])]

    def read(self, command):
        if command[:2] == ("image", "inspect"):
            product = dict(SOURCE_CANDIDATE, product_version=TARGET[1:])
            encoded = base64.b64encode(json.dumps(product).encode()).decode()
            return json.dumps(["AIVISION_RELEASE_MANIFEST_BASE64=" + encoded])
        if command[:2] == ("container", "ls"):
            volume = next((item[7:] for item in command if item.startswith("volume=")), None)
            items = self.users(volume) if volume else self.containers.values()
            return "\n".join(item["Id"] if "{{.ID}}" in command else item["Name"][1:] for item in items)
        if command[:2] == ("volume", "ls"):
            return "\n".join(self.volumes)
        if command[:2] == ("network", "ls"):
            return "\n".join(self.networks)
        if command[:2] == ("volume", "inspect") and "--format" not in command:
            return json.dumps([{"Driver": "local", "Labels": self.volumes[command[2]]}])
        if command[1] == "inspect" and command[0] in ("volume", "network"):
            return json.dumps(getattr(self, command[0] + "s")[command[-1]])
        if command[0] == "exec":
            return f"1024 /data\n{2 ** 32}"
        item = self.find(command[-1])
        if "{{json .State}}" in command:
            return json.dumps(item["State"])
        return json.dumps([item])

    def rename(self, args):
        item = self.find(args[0])
        del self.containers[item["Name"][1:]]
        item["Name"] = "/" + args[1]
        self.containers[args[1]] = item
        return ""

    def start(self, args):
        item = self.find(args[0])
        for mount in item["Mounts"]:
            content = self.contents[mount["Name"]]
            assert (item["Image"], content) in ((OLD_IMAGE, "original"), (NEW_IMAGE, "imported"))
        item["State"].update(Running=True, Status="running")
        return ""

    def stop(self, args):
        self.find(args[-1])["State"].update(Running=False, Status="exited", ExitCode=0, OOMKilled=False, Error="")
        return ""

    def create(self, args, state="created", mounts=None):
        name = args[args.index("--name") + 1]
        assert name not in self.containers
        mounts = mounts or [item for item in args if "source=" in item]
        volume = mounts[0].partition("source=")[2].partition(",")[0]
        item = container(name, volume, state)
        item.update(Id=(name.encode().hex() * 9)[-64:], Image=next(a for a in args if a in (OLD_IMAGE, NEW_IMAGE)))
        item["Mounts"] = [{"Name": m.partition("source=")[2].partition(",")[0], "Type": "volume", "RW": True,
                           "Destination": "/data"} for m in mounts]
        item["Config"]["Labels"] = dict(args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "--label")
        self.containers[name] = item
        return item["Id"]

    def run(self, args):
        """The attached migration helpers. The daemon outlives a killed client."""
        self.create(args, "running")
        item, step = self.containers[args[args.index("--name") + 1]], args[args.index(aio.MIGRATION) + 1]
        self.at("during")
        volumes = [mount["Name"] for mount in item["Mounts"]]
        if step == "export":
            assert item["Image"] == OLD_IMAGE and self.contents[volumes[0]] == "original"
            self.contents[volumes[1]] = "export"
        else:
            assert item["Image"] == NEW_IMAGE and [self.contents[v] for v in volumes] == ["export", ""]
            self.contents[volumes[1]] = "imported"
        self.stop([item["Id"]])
        return json.dumps(RECORD)

    def container_rm(self, args):
        force = "--force" in args
        for reference in [item for item in args if not item.startswith("--")]:
            item = self.find(reference)
            assert force or not item["State"]["Running"]
            del self.containers[item["Name"][1:]]
        return ""

    def volume_create(self, args):
        self.volumes[args[-1]] = dict(args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "--label")
        self.contents[args[-1]] = ""
        return ""

    def volume_rm(self, args):
        assert not self.users(args[0])
        del self.volumes[args[0]], self.contents[args[0]]
        return ""

    def network_create(self, args):
        self.networks[args[-1]] = dict(args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "--label")
        return ""

    def network_rm(self, args):
        del self.networks[args[0]]
        return ""


SOURCE_CANDIDATE = dict(source_repository=aio.REPO, release_tag=TARGET, source_sha="c" * 40, build_id="1.1")


class InterruptionTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        for redirect in (redirect_stdout, redirect_stderr):
            stack.enter_context(redirect(StringIO()))
        home = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(Path, "home", return_value=home))
        for name in ("verified_image", "check_ports", "save_upgrade_diagnostics"):
            stack.enter_context(patch.object(aio, name))
        stack.enter_context(patch.object(
            aio, "engine_version", side_effect={OLD_IMAGE: aio.OLD_ENGINE, NEW_IMAGE: aio.NEW_ENGINE}.get))
        stack.enter_context(patch.object(aio, "output", side_effect=lambda *a, **k: self.docker(*a, **k)))
        stack.enter_context(patch.object(subprocess, "run", side_effect=self.attached))
        self.manifest = dict(platform=PLATFORM, release_tag=TARGET, source_candidate=SOURCE_CANDIDATE)

    def attached(self, command, **_):
        try:
            return subprocess.CompletedProcess(command, 0, stdout=self.docker(*command))
        except subprocess.CalledProcessError as error:
            return subprocess.CompletedProcess(command, error.returncode, stdout="")

    def upgrade(self):
        aio.upgrade(SimpleNamespace(name=NAME, timeout=60), self.manifest, NEW_IMAGE)

    def recover(self):
        # Before the first change there is nothing to recover.
        if NAME + "-upgrading" in self.docker.containers or not self.docker.containers[NAME]["Id"] == SOURCE:
            aio.recover_upgrade(NAME, PLATFORM, 60)

    def check(self, volume, committed):
        """Exactly one instance serves, and the original data still exists."""
        docker, backup = self.docker, NAME + ("-before-upgrade" if volume == NAME + "-data" else "-before-seekdb-upgrade")
        target = aio.upgraded_volume(NAME)
        self.assertEqual([item["Name"][1:] for item in docker.containers.values() if item["State"]["Running"]], [NAME])
        self.assertEqual(docker.contents, {volume: "original", **({target: "imported"} if committed else {})})
        self.assertEqual(docker.containers[NAME]["Mounts"][0]["Name"], target if committed else volume)
        self.assertEqual(set(docker.containers), {NAME, backup} if committed else {NAME})
        self.assertEqual(docker.containers[backup if committed else NAME]["Id"], SOURCE)
        self.assertEqual(set(docker.networks), {NAME + "-network"})

    def committed(self):
        return any(NAME + suffix in self.docker.containers for suffix in aio.BACKUPS)

    def test_every_interruption_leaves_one_usable_instance(self):
        for volume in (NAME + "-data", NAME + "-data-v0-8-1"):
            start = Docker(volume)
            self.docker = deepcopy(start)
            self.upgrade()
            self.check(volume, committed=True)
            total, outcomes = self.docker.changes, set()
            for change in range(total):
                for moment in ("before", "during", "after"):
                    for error in (Killed(), KeyboardInterrupt(), subprocess.CalledProcessError(1, "docker")):
                        with self.subTest(volume=volume, change=change, moment=moment, error=type(error).__name__):
                            self.docker = deepcopy(start)
                            self.docker.interrupt((change, moment), error)
                            try:
                                self.upgrade()
                            except (Killed, KeyboardInterrupt, ValueError, subprocess.CalledProcessError):
                                pass
                            else:
                                self.assertEqual(moment, "during")
                                continue
                            committed = self.committed()
                            outcomes.add(committed)
                            # The first rename precedes the automatic recovery and leaves the original running.
                            if isinstance(error, Killed) or committed or change == 0:
                                self.recover()
                            self.check(volume, committed)
                            if not committed:
                                self.upgrade()
                                self.check(volume, committed=True)
            self.assertEqual(outcomes, {False, True})

    def test_recovery_can_itself_be_interrupted_anywhere(self):
        volume = NAME + "-data"
        start = Docker(volume)
        self.docker = deepcopy(start)
        self.upgrade()
        for change in range(self.docker.changes):
            stopped = deepcopy(start)
            stopped.interrupt((change, "after"), Killed())
            self.docker = stopped
            with self.assertRaises(Killed):
                self.upgrade()
            committed = self.committed()
            self.docker = deepcopy(stopped)
            self.docker.interrupt(None, None)
            self.recover()
            for step in range(self.docker.changes):
                for moment in ("before", "after"):
                    with self.subTest(change=change, step=step, moment=moment):
                        self.docker = deepcopy(stopped)
                        self.docker.interrupt((step, moment), Killed())
                        with self.assertRaises(Killed):
                            self.recover()
                        self.recover()
                        self.check(volume, committed)

    def test_new_engine_never_receives_the_original_or_its_working_copy(self):
        self.docker = Docker(NAME + "-data")
        with patch.object(self.docker, "run", wraps=self.docker.run) as run:
            self.upgrade()
        export, restore = [" ".join(call.args[0]).replace(aio.MIGRATION, "") for call in run.call_args_list]
        self.assertIn("type=volume,source=personal-data,target=/source,readonly", export)
        self.assertIn(f"{OLD_IMAGE} -I -c  export {aio.OLD_ENGINE}", export)
        self.assertIn(f"{NEW_IMAGE} -I -c  import {aio.NEW_ENGINE}", restore)
        self.assertNotIn("source=personal-data,", restore)
        self.assertNotIn("/work", restore)

    def test_wrong_engines_stop_before_any_change(self):
        for engines in ((aio.NEW_ENGINE, aio.NEW_ENGINE), (aio.OLD_ENGINE, aio.OLD_ENGINE)):
            self.docker = Docker(NAME + "-data")
            with patch.object(aio, "engine_version", side_effect=engines), self.assertRaisesRegex(ValueError, "migrates"):
                self.upgrade()
            self.assertEqual(self.docker.changes, 0)


FAKE_ENGINE = '''
import json, sys
from contextlib import contextmanager
from pathlib import Path

VERSION = {version!r}

class Instance:
    def __init__(self, path): self.path = Path(path)
    def connection_options(self): return {{"path": self.path}}
    def close(self): pass

def open(path):
    if (Path(path) / "engine").read_text() != VERSION: raise RuntimeError("other format")
    return Instance(path)
'''
FAKE_TOOL = '''
import shutil, sys
from pathlib import Path
import pylibseekdb

path = Path(sys.argv[1])
if {name!r} == "dump":
    sys.stdout.write((path / "rows.json").read_text())
else:
    data = sys.stdin.read()
    if not data.endswith("}}"): sys.exit(1)
    path.mkdir()
    (path / "engine").write_text(pylibseekdb.VERSION)
    (path / "rows.json").write_text(data)
'''
FAKE_CLIENT = '''
import json
from contextlib import contextmanager
import pylibseekdb

class cursors: SSCursor = None

class Connection:
    def __init__(self, path): self.data = json.loads((path / "rows.json").read_text())
    def __enter__(self): return self
    def __exit__(self, *_): pass
    @contextmanager
    def cursor(self, kind=None): yield Cursor(self.data)

class Cursor:
    def __init__(self, data): self.data = data
    def execute(self, sql):
        names = sql.split("`")[1::2]
        if sql == "SELECT VERSION()": rows = [("5.7.25-OceanBase seekdb-v" + pylibseekdb.VERSION + ".0",)]
        elif sql == "SHOW DATABASES": rows = [(name,) for name in ["mysql", *self.data]]
        elif sql.startswith("SHOW FULL"): rows = [(t, "BASE TABLE") for t in self.data[names[0]]]
        elif sql.startswith("SHOW CREATE"): rows = [(names[1], self.data[names[0]][names[1]]["ddl"])]
        elif sql.startswith("SELECT"): rows = [tuple(row) for row in self.data[names[0]][names[1]]["rows"]]
        else: rows = []
        self.rows = rows
    def fetchall(self): return self.rows
    def __iter__(self): return iter(self.rows)

def connect(path, **_): return Connection(path)
'''


class MigrationScriptTests(unittest.TestCase):
    """Run the script that the helpers execute, with a file in place of each engine."""

    ddl = ("CREATE TABLE `t` (\n  `id` int,\n  CONSTRAINT `b` FOREIGN KEY,\n  CONSTRAINT `a` FOREIGN KEY\n"
           ") ORGANIZATION INDEX AUTO_INCREMENT = 7 COMPRESSION = 'zstd_1.3.8' TABLET_SIZE = 1")

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for version in ("1.4.0", "1.4.1"):
            package = self.root / version / "pylibseekdb"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text(FAKE_ENGINE.format(version=version))
            for name in ("dump", "restore"):
                (package / f"{name}.py").write_text(FAKE_TOOL.format(name=name))
            (package.parent / "pymysql.py").write_text(FAKE_CLIENT)
        for folder in ("source/seekdb", "export", "work", "data"):
            (self.root / folder).mkdir(parents=True)
        self.rows = {schema: {"t": {"ddl": self.ddl, "rows": [[1, schema], [2, None]]}} for schema in aio.DATABASES}
        (self.root / "source/seekdb/engine").write_text("1.4.0")
        (self.root / "source/seekdb/rows.json").write_text(json.dumps(self.rows))
        (self.root / "source/settings.json").write_text("private")

    def run_step(self, step, *paths, version=None, claim=None):
        version = version or {"export": "1.4.0", "import": "1.4.1"}[step]
        engine = {"export": aio.OLD_ENGINE, "import": aio.NEW_ENGINE}[step]
        installed = claim or {"1.4.0": aio.OLD_ENGINE, "1.4.1": aio.NEW_ENGINE}[version]
        # Isolated mode ignores PYTHONPATH, so put the stand-ins on the path inside the script.
        prefix = (f"import sys; sys.path.insert(0, {str(self.root / version)!r}); import importlib.metadata\n"
                  f"importlib.metadata.version = lambda _: {installed!r}\n")
        script = prefix + aio.MIGRATION.replace(
            '"-m", "pylibseekdb." + name', f'"-c", "import sys, runpy; sys.path.insert(0, {str(self.root / version)!r}); '
            'runpy.run_module(sys.argv.pop(1), run_name=\'__main__\')", "pylibseekdb." + name')
        return subprocess.run([aio.sys.executable, "-I", "-c", script, step, engine,
                               *(str(self.root / path) for path in paths)], capture_output=True, text=True)

    def export(self, **kwargs):
        return self.run_step("export", "source", "export", "work", **kwargs)

    def restore(self, **kwargs):
        return self.run_step("import", "export", "data", **kwargs)

    def change_export(self, change):
        path = self.root / "export/seekdb.sql.gz"
        path.write_bytes(gzip.compress(change(gzip.decompress(path.read_bytes()).decode()).encode()))

    def assert_rejected(self, result, code):
        self.assertEqual(result.returncode, code, result.stderr)
        # Without the marker, the target image refuses to open what is there.
        self.assertFalse((self.root / "data/seekdb-format").exists())

    def test_verified_copy_gets_the_other_state_and_the_format_marker(self):
        exported = self.export()
        self.assertEqual(exported.returncode, 0, exported.stderr)
        self.assertFalse(list((self.root / "work").iterdir()))
        self.change_export(lambda text: text.replace("zstd_1.3.8", "zstd").replace("= 7", "= 1000001"))
        restored = self.restore()
        self.assertEqual(restored.returncode, 0, restored.stderr)
        table = json.loads(restored.stdout)["databases"]["aivision"]["t"]
        self.assertEqual((table["rows"], table["next_id"]), (2, 1000001))
        self.assertEqual((self.root / "data/settings.json").read_text(), "private")
        self.assertEqual((self.root / "data/seekdb-format").read_text(), "1.4.1\n")
        self.assertEqual(json.loads((self.root / "source/seekdb/rows.json").read_text()), self.rows)

    def test_nonempty_destination_is_rejected_untouched(self):
        self.assertEqual(self.export().returncode, 0)
        (self.root / "data/foreign").write_text("keep")
        self.assert_rejected(self.restore(), 20)
        self.assertEqual([path.name for path in (self.root / "data").iterdir()], ["foreign"])

    def test_another_engine_is_rejected_before_it_opens_a_database(self):
        self.assert_rejected(self.export(version="1.4.1"), 21)
        self.assertFalse(list((self.root / "work").iterdir()))
        self.assertEqual(self.export().returncode, 0)
        self.assert_rejected(self.restore(version="1.4.0"), 21)
        self.assertFalse(list((self.root / "data").iterdir()))

    def test_truncated_or_different_import_is_rejected(self):
        self.assertEqual(self.export().returncode, 0)
        path = self.root / "export/seekdb.sql.gz"
        complete = path.read_bytes()
        changes = {
            "lost row": lambda text: text.replace(', [2, null]', "", 1),
            "changed value": lambda text: text.replace('[1, "signoz"]', '[1, "other"]'),
            "changed column": lambda text: text.replace("`id` int", "`id` bigint", 1),
            "reused ids": lambda text: text.replace("= 7", "= 3", 1),
            "lost database": lambda text: json.dumps({k: v for k, v in json.loads(text).items() if k != "agentlens"}),
        }
        for label, change in changes.items():
            with self.subTest(label):
                self.change_export(change)
                self.assertNotEqual(path.read_bytes(), complete)
                self.assert_rejected(self.restore(), 23)
                self.clear()
        path.write_bytes(complete[:len(complete) // 2])
        self.assert_rejected(self.restore(), 1)

    def clear(self):
        aio.shutil.rmtree(self.root / "data")
        (self.root / "data").mkdir()
        (self.root / "export/seekdb.sql.gz").write_bytes(gzip.compress(json.dumps(self.rows).encode()))


class CandidateTagTests(unittest.TestCase):
    def test_new_engine_never_takes_the_tag_of_a_published_image(self):
        for architecture in ("amd64", "arm64"):
            new = build_candidate.local_tag("0.8.1", architecture)
            self.assertNotEqual(new, f"aiv-all-in-one:0.8.1-{architecture}")
            wheels = {name.replace(aio.NEW_ENGINE, aio.OLD_ENGINE): digest
                      for name, digest in build.PLATFORMS[architecture]["wheels"].items()}
            with patch.dict(build.PLATFORMS[architecture], wheels=wheels):
                self.assertNotEqual(new, build_candidate.local_tag("0.8.1", architecture))

    def test_installer_and_image_agree_on_the_engine(self):
        for platform in build.PLATFORMS.values():
            self.assertTrue(any(name.startswith(f"pylibseekdb-{aio.NEW_ENGINE}-") for name in platform["wheels"]))


if __name__ == "__main__":
    unittest.main()
