"""Installer failure boundaries. No test needs a running Docker daemon."""

import base64
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import socket
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_personal_smoke import installer as aio


NAME, SOURCE = "personal", "a" * 64
TARGET, PLATFORM = aio.UPGRADE_TARGET, "linux/arm64"
COPY, WORK, DUMP = aio.upgraded_volume(NAME), aio.work_volume(NAME), aio.dump_volume(NAME)


def container(name, volume, state="running"):
    return {
        "Id": SOURCE if volume == "personal-data" else "b" * 64, "Name": "/" + name,
        "Config": {
            "Labels": {aio.OWNER: NAME},
            "Env": ["AIVISION_PUBLIC_BASE_URL=http://127.0.0.1:1234",
                    "AIVISION_OTLP_INGEST_ENDPOINT=http://127.0.0.1:9876",
                    "AIVISION_TELEMETRY_IMPORT_ENABLED=true", "UNRELATED_SETTING=private"],
        },
        "Image": "sha256:" + "d" * 64,
        "Mounts": [{"Name": volume, "Destination": "/data", "RW": True, "Type": "volume"}],
        "HostConfig": {"NetworkMode": "personal-network", "RestartPolicy": {"Name": "no"}, "AutoRemove": False,
                       "PortBindings": {p: [{"HostIp": "127.0.0.1", "HostPort": port}]
                                        for p, port in (("5174/tcp", "1234"), ("4318/tcp", "9876"))}},
        "State": {"Running": state == "running", "Status": state, "Health": {"Status": "healthy"}},
    }


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(redirect_stdout(StringIO()))
        self.source = container(NAME, NAME + "-data")
        self.args = SimpleNamespace(name=NAME, timeout=60)
        product = dict(source_repository=aio.REPO, release_tag=TARGET, source_sha="c" * 40, build_id="1.1")
        self.manifest = dict(schema_version=2, platform=PLATFORM, release_tag=TARGET, source_candidate=product,
                             image_id="sha256:" + "e" * 64)
        self.encoded = base64.b64encode(json.dumps(dict(product, product_version=TARGET[1:])).encode()).decode()
        self.output = self.mock("output", side_effect=self.docker)
        self.output_input = self.mock("output_input", side_effect=self.docker)
        self.info = self.mock("container_info", side_effect=lambda n: self.source if n == NAME else None)
        self.mock("verified_image")
        self.mock("verify_resource", return_value=True)
        self.stop = self.mock("clean_stop")
        self.logical = aio.migrate_logical
        self.migrate = self.mock("migrate_logical", return_value="stage")
        self.report = self.mock("write_migration_report")
        self.wait = self.mock("wait_healthy")
        self.ports = self.mock("check_ports")
        self.volume_labels = {aio.OWNER: NAME, aio.RELEASE: "v0.8.1"}
        self.volumes, self.upgrade_owner, self.upgrade_users = set(), SOURCE, ""
        self.users, self.free = SOURCE, 2 ** 31
        self.commands = []

    def mock(self, name, **kwargs):
        return self.stack.enter_context(patch.object(aio, name, **kwargs))

    def docker(self, _, *cmd, **kwargs):
        self.commands.append(cmd)
        if cmd[:2] == ("image", "inspect"):
            return json.dumps(["AIVISION_RELEASE_MANIFEST_BASE64=" + self.encoded])
        if cmd[:2] == ("volume", "ls"):
            return "\n".join(self.volumes)
        if cmd[:2] == ("volume", "create"):
            self.volumes.add(cmd[-1])
        if cmd[:2] == ("volume", "inspect"):
            labels = self.volume_labels if cmd[-1] == NAME + "-data" else aio.upgrade_labels(
                NAME, self.upgrade_owner, self.manifest["release_tag"])
            if "--format" in cmd:
                return json.dumps(labels)
            return json.dumps([{"Driver": "local", "Labels": labels}])
        if cmd[:2] == ("volume", "rm"):
            self.volumes.remove(cmd[-1])
            if cmd[-1] == COPY:
                self.free = 2 ** 31
        if cmd[:2] == ("container", "ls"):
            return self.users if "volume=personal-data" in cmd else self.upgrade_users
        if cmd[0] == "exec":
            return f"1024 /data\n512 /data/seekdb\n{self.free}"
        if cmd[0] == "run" and "df -B1" in cmd[-1]:
            return str(self.free)
        if "data" in kwargs:
            engine = aio.SOURCE_ENGINE if "export" in cmd else aio.TARGET_ENGINE
            return json.dumps({"engine": {"pylibseekdb": engine, "version": engine.split(".post")[0], "ob_version": engine},
                               "sql_bytes": 1024 ** 2,
                               "databases": {db: {"tables": {}, "views": []} for db in aio.MIGRATION_DATABASES},
                               "validate_ms": 1})
        if cmd[0] == "create":
            return "stage" if "personal-upgrade-check" in cmd else "live"
        return ""

    def run_upgrade(self):
        aio.upgrade(self.args, self.manifest, "image")

    def test_preflight_fails_before_any_disruption(self):
        reserved = ("personal-upgrade-export", "personal-upgrade-import", "personal-before-upgrade")
        for change in ("disk", "owner", "v0.8.0", "v0.7.1", "v0.7.0", "restart", "auto remove", "shared",
                       "identity", "ports", COPY, WORK, DUMP, *reserved, "mount"):
            with self.subTest(change=change):
                self.source = container(NAME, "personal-data")
                if change == "mount":
                    self.source["Mounts"][0]["Name"] = "personal-data-v0-8-1"
                containers = {NAME: self.source}
                if change in reserved:
                    containers[change] = self.source
                self.info.side_effect = containers.get
                self.volumes = {change} if change in (COPY, WORK, DUMP) else set()
                self.free = 1024 ** 3 + 1024 + 2 * 512 - 1 if change == "disk" else 2 ** 31
                self.volume_labels = {aio.OWNER: "other" if change == "owner" else NAME,
                                      aio.RELEASE: change if change.startswith("v") else "v0.8.1"}
                self.source["HostConfig"]["RestartPolicy"]["Name"] = "always" if change == "restart" else "no"
                self.source["HostConfig"]["AutoRemove"] = change == "auto remove"
                self.users = SOURCE + "\nextra" if change == "shared" else SOURCE
                self.manifest["source_candidate"]["build_id"] = "2.2" if change == "identity" else "1.1"
                if change == "ports":
                    self.source["HostConfig"]["PortBindings"]["5174/tcp"][0]["HostIp"] = "0.0.0.0"
                with self.assertRaises(ValueError):
                    self.run_upgrade()
                self.stop.assert_not_called()
                self.assertFalse(any(c[0] in ("rename", "start", "run") or "create" in c for c in self.commands))

    def run_logical_upgrade(self):
        stopped = container("personal-upgrading", "personal-data", "exited")
        self.stop.side_effect = lambda _: setattr(self.info, "side_effect", {"personal-upgrading": stopped}.get)
        self.migrate.side_effect = self.logical
        self.run_upgrade()

    def test_offline_preview_and_daily_keep_the_candidate_identity(self):
        args = SimpleNamespace(name=NAME, upgrade=True, image_source="archive", archive_format="auto", timeout=60)
        self.migrate.side_effect = self.logical
        stopped = container("personal-upgrading", "personal-data", "exited")
        self.stop.side_effect = lambda _: setattr(self.info, "side_effect", {"personal-upgrading": stopped}.get)
        for release in ("v0.8.1", "v0.8.1-daily.20261231.2"):
            with self.subTest(release=release), patch.object(aio, "local_image", return_value=None), \
                    patch.object(aio, "image_archive", return_value=("archive", "digest", 1)), \
                    patch.object(subprocess, "run"):
                self.info.side_effect = {NAME: self.source}.get
                self.commands.clear()
                self.volumes.clear()
                self.manifest["release_tag"] = self.manifest["source_candidate"]["release_tag"] = release
                product = dict(self.manifest["source_candidate"], product_version=release[1:])
                self.encoded = base64.b64encode(json.dumps(product).encode()).decode()
                aio.deploy(args, Path("."), None, self.manifest, {}, False)
                created, = [cmd for cmd in self.commands if cmd[:2] == ("volume", "create") and cmd[-1] == COPY]
                self.assertIn(f"{aio.RELEASE}={release}", created)
                self.assertIn(f"{aio.IMAGE_ID}={self.manifest['image_id']}", created)

    def test_published_source_is_not_an_upgrade_target(self):
        manifest = dict(self.manifest, release_tag="v0.8.1",
                        image_id="sha256:" + aio.UPGRADE_SOURCES["v0.8.1"][PLATFORM])
        with self.assertRaisesRegex(ValueError, "candidate"):
            aio.deploy(SimpleNamespace(upgrade=True), None, None, manifest, {}, False)
        with self.assertRaisesRegex(ValueError, "candidate"):
            aio.deploy(SimpleNamespace(upgrade=True), None, None, dict(self.manifest, schema_version=1), {}, False)
        self.stop.assert_not_called()

    def test_new_engine_never_mounts_source_or_work_copy(self):
        self.run_logical_upgrade()
        copy, = [cmd for cmd in self.commands if "personal-upgrade-copy" in cmd and cmd[0] == "run"]
        self.assertIn(self.source["Image"], copy)
        self.assertIn("type=volume,source=personal-data,target=/source,readonly,volume-nocopy", copy)
        self.assertIn('test -z "$(ls -A /target)"', copy[-1])
        self.assertIn("cp -a /source/seekdb /work/seekdb", copy[-1])
        self.assertIn("!= /source/seekdb", copy[-1])
        export, restore = self.output_input.call_args_list
        for call, phase, image, volume in ((export, "export", self.source["Image"], WORK),
                                           (restore, "import", "image", COPY)):
            args = call.args
            self.assertEqual(call.kwargs["data"], aio.SEEKDB_MIGRATION_HELPER)
            self.assertIn("-i", args)
            self.assertEqual(args[args.index(image) + 1:args.index(image) + 3], ("-", phase))
            mounts = [args[i + 1].split(",")[:3] for i, arg in enumerate(args) if arg == "--mount"]
            self.assertCountEqual(mounts, [["type=volume", f"source={volume}", "target=/data"],
                                           ["type=volume", f"source={DUMP}", "target=/dump"]])
        release = self.commands.index(("container", "rm", "personal-upgrade-export", "personal-upgrade-copy"))
        self.assertLess(release, self.commands.index(("volume", "rm", WORK)))
        self.assertLess(self.commands.index(("volume", "rm", WORK)), self.commands.index(restore.args[1:]))
        self.assertLess(self.commands.index(("volume", "rm", DUMP)), self.commands.index(("start", "stage")))
        self.wait.assert_any_call("stage", "personal-upgrade-check", 60, temporary=True)

    def test_migration_report_captures_validated_databases_and_cutover(self):
        self.run_logical_upgrade()
        self.report.assert_called_once()
        _, report = self.report.call_args.args
        self.assertEqual(report["engines"]["source"]["pylibseekdb"], aio.SOURCE_ENGINE)
        self.assertEqual(report["engines"]["target"]["pylibseekdb"], aio.TARGET_ENGINE)
        self.assertTrue(report["schema_match"])
        self.assertEqual(report["databases"]["before"], report["databases"]["after"])
        self.assertCountEqual(report["databases"]["before"], ("aivision", "signoz", "agentlens"))
        self.assertEqual(report["retained_volume"], "personal-data")
        self.assertEqual(report["retained_container"], "personal-before-upgrade")
        self.assertEqual(report["active_volume"], COPY)
        self.assertTrue(report["cutover_at"])
        self.assertEqual(report["timings_ms"]["validate"], 1)
        self.assertCountEqual(report["timings_ms"],
                              ("quiesce", "copy", "export", "import", "validate", "check", "cutover", "total"))

    def test_invalid_migration_reports_restore_source_before_application_start(self):
        def invalid_report(*args, **kwargs):
            report = json.loads(self.docker(*args, **kwargs))
            if change == "missing database":
                del report["databases"]["agentlens"]
            elif "import" in args:
                if change == "engine":
                    report["engine"]["pylibseekdb"] = aio.SOURCE_ENGINE
                elif change == "SQL version":
                    report["engine"]["version"] = aio.SOURCE_ENGINE.split(".post")[0]
                else:
                    report["databases"]["signoz"]["views"] = ["extra"]
            return json.dumps(report)

        self.output_input.side_effect = invalid_report
        for change in ("missing database", "engine", "SQL version", "schema"):
            with self.subTest(change=change):
                self.info.side_effect = {NAME: self.source}.get
                with self.assertRaises(ValueError):
                    self.run_logical_upgrade()
                self.assertNotIn(("start", "stage"), self.commands)
                self.assertEqual(self.commands[-1], ("rename", SOURCE, NAME))
                self.report.assert_not_called()

    def test_work_volume_removed_before_import_and_space_rechecked(self):
        self.free = 1024 ** 3 + 1024 ** 2
        with self.assertRaisesRegex(ValueError, "Insufficient disk space"):
            self.run_logical_upgrade()
        self.output_input.assert_called_once()
        self.assertIn("export", self.output_input.call_args.args)
        check, = [i for i, cmd in enumerate(self.commands) if cmd[0] == "run" and "df -B1" in cmd[-1]]
        self.assertLess(self.commands.index(("volume", "rm", WORK)), check)
        for volume in (COPY, DUMP):
            self.assertLess(self.commands.index(("volume", "rm", volume)), self.commands.index(("start", SOURCE)))
        self.assertEqual(self.commands[-1], ("rename", SOURCE, NAME))

    def test_unpublished_migration_failure_recovers_without_starting_target(self):
        self.migrate.side_effect = ValueError("migration")
        recovery = self.mock("recover_upgrade")
        with self.assertRaisesRegex(ValueError, "migration"):
            self.run_upgrade()
        recovery.assert_called_once_with(NAME, PLATFORM, 60)
        self.assertNotIn(("start", "live"), self.commands)

    def assert_recovered(self, helpers, volumes):
        cleanup = [self.commands.index(("container", "rm", "--force", helper)) for helper in helpers]
        for volume in volumes:
            removal = self.commands.index(("volume", "rm", volume))
            self.assertLess(max(cleanup), removal)
            self.assertLess(removal, self.commands.index(("start", SOURCE)))
        self.assertNotIn(("volume", "rm", "personal-data"), self.commands)
        self.assertEqual(self.commands[-1], ("rename", SOURCE, NAME))
        self.report.assert_not_called()

    def test_import_failure_recovers_original_and_removes_all_temporaries(self):
        def fail_import(*args, **kwargs):
            if "export" in args:
                return self.docker(*args, **kwargs)
            helper = {"Id": "import", "Config": {"Labels": aio.upgrade_labels(NAME, SOURCE, TARGET)},
                      "State": {"Status": "exited", "ExitCode": 4}}
            self.info.side_effect = {
                "personal-upgrading": container("personal-upgrading", "personal-data", "exited"),
                "personal-upgrade-import": helper,
                "personal-upgrade-check": dict(helper, Id="stage", State={"Status": "created"}),
            }.get
            raise subprocess.CalledProcessError(4, args)

        self.output_input.side_effect = fail_import
        diagnostics = self.mock("save_upgrade_diagnostics")
        with redirect_stderr(StringIO()), self.assertRaisesRegex(ValueError, "seekdb import failed .*exit 4"):
            self.run_logical_upgrade()
        diagnostics.assert_called_once()
        self.assertEqual(diagnostics.call_args.args[-1], "import")
        self.assert_recovered(("stage", "import"), (COPY, DUMP))
        self.assertLess(self.commands.index(("volume", "rm", WORK)), self.commands.index(("start", SOURCE)))
        self.assertNotIn(("start", "stage"), self.commands)

    def test_migration_exhausts_space_after_preflight(self):
        def fill_disk(*args, **kwargs):
            self.free = 0
            self.volumes.add(COPY)
            helper = {"Id": "copy", "Config": {"Labels": aio.upgrade_labels(NAME, SOURCE, TARGET)}}
            self.info.side_effect = {
                "personal-upgrading": container("personal-upgrading", "personal-data", "exited"),
                "personal-upgrade-copy": helper,
            }.get
            raise ValueError("migration ran out of space")

        def readiness(*args):
            if not self.free:
                raise ValueError("original database cannot start on a full disk")

        self.migrate.side_effect = fill_disk
        self.wait.side_effect = readiness
        with self.assertRaisesRegex(ValueError, "migration ran out of space"):
            self.run_upgrade()
        self.wait.assert_called_once_with(SOURCE, "personal-upgrading", 300)
        self.assert_recovered(("copy",), (COPY,))

    def test_recovery_preserves_foreign_and_in_use_copies(self):
        self.info.side_effect = {"personal-upgrading": container(
            "personal-upgrading", "personal-data", "exited")}.get
        for owner, users in (("c" * 64, ""), (SOURCE, "other-container")):
            with self.subTest(owner=owner, users=users):
                self.volumes.add(COPY)
                self.upgrade_owner, self.upgrade_users = owner, users
                with self.assertRaises(ValueError):
                    aio.recover_upgrade(NAME, PLATFORM, 20)
                self.assertFalse(any("rm" in c or c[0] in ("start", "rename") for c in self.commands))

    def test_recovery_refuses_foreign_dump_or_work_volume(self):
        self.info.side_effect = {"personal-upgrading": container(
            "personal-upgrading", "personal-data", "exited")}.get
        self.upgrade_owner = "c" * 64
        for volume in (WORK, DUMP):
            with self.subTest(volume=volume):
                self.volumes = {volume}
                with self.assertRaises(ValueError):
                    aio.recover_upgrade(NAME, PLATFORM, 20)
                self.assertFalse(any("rm" in c or c[0] in ("start", "rename") for c in self.commands))

    def test_recover_interrupted_export_reclaims_all_volumes_before_restart(self):
        self.volumes = {COPY, WORK, DUMP}
        labels = aio.upgrade_labels(NAME, SOURCE, TARGET)
        self.info.side_effect = {
            "personal-upgrading": container("personal-upgrading", "personal-data", "exited"),
            "personal-upgrade-copy": {"Id": "copy", "Config": {"Labels": labels}, "State": {"Status": "exited"}},
            "personal-upgrade-export": {"Id": "export", "Config": {"Labels": labels}, "State": {"Status": "running"}},
        }.get
        self.mock("save_upgrade_diagnostics")
        with redirect_stderr(StringIO()):
            aio.recover_upgrade(NAME, PLATFORM, 20)
        self.assert_recovered(("copy", "export"), (COPY, WORK, DUMP))

    def test_ports_and_config_preserved_and_ambiguous_start_never_rolls_back(self):
        recovery = self.mock("recover_upgrade")
        stopped = container("personal-upgrading", "personal-data", "exited")
        self.stop.side_effect = lambda _: setattr(self.info, "side_effect", {"personal-upgrading": stopped}.get)
        self.wait.side_effect = ValueError("readiness")
        with self.assertRaisesRegex(ValueError, "Cutover committed"):
            self.run_upgrade()
        recovery.assert_not_called()
        self.ports.assert_called_once_with(1234, 9876)
        create, = [c for c in self.commands if c[0] == "create"]
        self.assertIn("127.0.0.1:1234:5174", create)
        self.assertIn("127.0.0.1:9876:4318", create)
        self.assertIn("AIVISION_TELEMETRY_IMPORT_ENABLED=true", create)
        self.assertNotIn("UNRELATED_SETTING=private", create)
        self.assertIn(f"type=volume,source={COPY},target=/data", create)
        commit = ("rename", SOURCE, "personal-before-upgrade")
        self.assertLess(self.commands.index(commit), self.commands.index(("start", "live")))

    def test_busy_installed_port_still_allows_rollback(self):
        recovery = self.mock("recover_upgrade")
        stopped = container("personal-upgrading", "personal-data", "exited")
        self.stop.side_effect = lambda _: setattr(self.info, "side_effect", {"personal-upgrading": stopped}.get)
        self.ports.side_effect = ValueError("Cannot bind local port 9876")
        with self.assertRaisesRegex(ValueError, "port 9876"):
            self.run_upgrade()
        recovery.assert_called_once_with(NAME, PLATFORM, 60)
        self.assertNotIn(("rename", SOURCE, "personal-before-upgrade"), self.commands)
        self.assertNotIn(("start", "live"), self.commands)

    def test_report_failure_after_cutover_never_restarts_the_backup(self):
        self.report.side_effect = OSError("full disk")
        with self.assertRaisesRegex(ValueError, "Cutover committed.*healthy"):
            self.run_logical_upgrade()
        self.assertIn(("start", "live"), self.commands)
        self.assertNotIn(("start", SOURCE), self.commands)

    def test_recover_while_docker_stop_still_pending(self):
        self.info.side_effect = lambda n: self.source if n == "personal-upgrading" else None
        aio.recover_upgrade(NAME, PLATFORM, 20)
        self.assertLess(self.commands.index(("stop", "--time", "120", SOURCE)), self.commands.index(("start", SOURCE)))
        self.wait.assert_called_once_with(SOURCE, "personal-upgrading", 300)
        self.assertEqual(self.commands[-1], ("rename", SOURCE, NAME))

    def test_restart_failure_keeps_recovery_marker_and_names_the_command(self):
        self.info.side_effect = {"personal-upgrading": container(
            "personal-upgrading", "personal-data", "exited")}.get
        self.volumes.add(COPY)

        def fail_start(*args):
            result = self.docker(*args)
            if args[1:] == ("start", SOURCE):
                raise subprocess.CalledProcessError(1, "docker start")
            return result

        self.output.side_effect = fail_start
        with self.assertRaisesRegex(ValueError, "original ports.*--recover-upgrade --name personal"):
            aio.recover_upgrade(NAME, PLATFORM, 20)
        self.assertEqual(self.output.call_args.args, ("docker", "start", SOURCE))
        self.assertFalse(self.volumes)
        self.assertNotIn(("rename", SOURCE, NAME), self.commands)
        self.output.side_effect = self.docker
        aio.recover_upgrade(NAME, PLATFORM, 20)
        self.assertEqual(self.commands.count(("volume", "rm", COPY)), 1)
        self.assertEqual(self.commands[-1], ("rename", SOURCE, NAME))

    def test_recovery_keeps_the_committed_copy_after_new_writes(self):
        live = container(NAME, COPY, "exited")
        live["Config"]["Labels"][aio.UPGRADE_FROM] = SOURCE
        self.info.side_effect = {NAME: live, "personal-before-upgrade": container(
            "personal-before-upgrade", "personal-data", "exited")}.get
        aio.recover_upgrade(NAME, PLATFORM, 20)
        self.assertIn(("start", live["Id"]), self.commands)
        self.assertNotIn(("start", SOURCE), self.commands)
        self.assertFalse(any("rm" in c for c in self.commands))

    def test_recovery_refuses_running_target_or_foreign_helper(self):
        for resource in (NAME, "personal-upgrade-copy", "personal-upgrade-import", "personal-upgrade-export"):
            with self.subTest(resource=resource):
                other = container(resource, COPY)
                other["Config"]["Labels"] = aio.upgrade_labels(NAME, SOURCE if resource == NAME else "c" * 64, TARGET)
                self.info.side_effect = {"personal-upgrading": self.source, resource: other}.get
                with self.assertRaises(ValueError):
                    aio.recover_upgrade(NAME, PLATFORM, 20)
                self.assertFalse(any("rm" in c or c[0] == "start" for c in self.commands))

    def test_missing_committed_volume_cannot_fall_back_to_backup(self):
        self.info.side_effect = {"personal-before-upgrade": self.source}.get
        with self.assertRaisesRegex(ValueError, "stale backup"):
            aio.instance_volume(NAME)

    def test_previous_installer_cannot_reuse_backup_after_cutover(self):
        self.info.side_effect = {"personal-before-upgrade": self.source}.get
        self.volumes = {COPY, "personal-data"}
        with patch.object(aio, "UPGRADE_TARGET", "v0.8.1"), self.assertRaisesRegex(ValueError, "stale backup"):
            aio.instance_volume(NAME)


class OrdinaryInstallTests(unittest.TestCase):
    def test_either_port_in_use_blocks_binding(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            for ports in ((port, 0), (0, port)):
                with self.assertRaisesRegex(ValueError, f"Cannot bind local port {port}"):
                    aio.check_ports(*ports)

    def test_chained_volume_cannot_be_mistaken_for_a_fresh_install(self):
        with patch.object(aio, "output", side_effect=["personal-data-v0-8-1", ""]):
            with self.assertRaisesRegex(ValueError, "original installer"):
                aio.instance_volume(NAME)

    def test_existing_source_volume_still_requires_its_own_release(self):
        with patch.object(aio, "output", side_effect=["personal-data", json.dumps({
                aio.OWNER: NAME, aio.RELEASE: "v0.8.1"})]):
            with self.assertRaisesRegex(ValueError, "different All-in-One release"):
                aio.verify_resource("volume", "personal-data", {aio.OWNER: NAME, aio.RELEASE: TARGET})

    def check_volume(self, manifest, labels):
        volume = "personal-data"
        with patch.object(aio, "output", side_effect=[volume, "", "", volume, json.dumps(labels)]):
            return aio.check_resources(NAME, manifest)[1]

    def test_same_tag_rebuild_cannot_open_old_seekdb(self):
        for platform, digest in aio.UPGRADE_SOURCES["v0.8.1"].items():
            manifest = {"platform": platform, "release_tag": "v0.8.1", "image_id": "sha256:" + "a" * 64}
            labels = {aio.OWNER: NAME, aio.RELEASE: "v0.8.1"}
            with self.subTest(platform=platform):
                with self.assertRaisesRegex(ValueError, "Only the original v0.8.1 image"):
                    self.check_volume(manifest, labels)
                manifest["image_id"] = "sha256:" + digest
                self.check_volume(manifest, labels)

    def test_daily_recreation_requires_the_recorded_image_even_when_the_tag_matches(self):
        manifest = {"release_tag": "v0.8.1-daily.20261231", "image_id": "sha256:" + "a" * 64}
        with patch.object(aio, "output", return_value=""):
            labels = aio.check_resources(NAME, manifest)[1]
        self.check_volume(manifest, labels)
        manifest["image_id"] = "sha256:" + "b" * 64
        for existing in (labels, {aio.OWNER: NAME, aio.RELEASE: manifest["release_tag"]}):
            with self.subTest(existing=existing), self.assertRaisesRegex(ValueError, "original"):
                self.check_volume(manifest, existing)
