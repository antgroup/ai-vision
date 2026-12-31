"""Installer failure boundaries. No test needs a running Docker daemon."""

import base64
from contextlib import ExitStack, redirect_stdout
from io import StringIO
import json
import socket
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_personal_smoke import installer as aio


NAME, SOURCE = "personal", "a" * 64
TARGET, PLATFORM = "v0.8.1", "linux/arm64"
COPY = "personal-data-seekdb-1-4-1"
LEGACY = "personal-data-v0-8-1"
PRIOR = "personal-before-upgrade"
CHAIN_BACKUP = "personal-before-seekdb-upgrade"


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
        self.args = SimpleNamespace(name=NAME, timeout=60, migration_report=None)
        product = dict(source_repository=aio.REPO, release_tag=TARGET, source_sha="c" * 40, build_id="1.1")
        self.manifest = dict(platform=PLATFORM, release_tag=TARGET, source_candidate=product)
        self.encoded = base64.b64encode(json.dumps(dict(product, product_version="0.8.1")).encode()).decode()
        self.output = self.mock("output", side_effect=self.docker)
        self.info = self.mock("container_info", side_effect=lambda n: self.source if n == NAME else None)
        self.mock("verified_image")
        self.mock("verify_resource", return_value=True)
        self.stop = self.mock("clean_stop")
        self.engine = self.mock("engine_version", side_effect=lambda image:
                                aio.NEW_ENGINE if image == "image" else aio.OLD_ENGINE)
        self.migrate = self.mock("migrate_databases")
        self.stage = self.mock("check_migrated_instance")
        self.wait = self.mock("wait_healthy")
        self.ports = self.mock("check_ports")
        self.volume_labels = {aio.OWNER: NAME, aio.RELEASE: "v0.7.1"}
        self.copy_exists, self.copy_owner, self.copy_users = False, SOURCE, ""
        self.users, self.free = SOURCE, 2 ** 31
        self.commands = []

    def mock(self, name, **kwargs):
        return self.stack.enter_context(patch.object(aio, name, **kwargs))

    def docker(self, _, *cmd, **kwargs):
        self.commands.append(cmd)
        if cmd[:2] == ("image", "inspect"):
            return json.dumps(["AIVISION_RELEASE_MANIFEST_BASE64=" + self.encoded])
        if cmd[:2] == ("volume", "ls"):
            return COPY if self.copy_exists else ""
        if cmd[:2] == ("volume", "inspect"):
            labels = self.volume_labels if cmd[-1] == NAME + "-data" else {
                **aio.upgrade_labels(NAME, self.copy_owner, TARGET), aio.SEEKDB: aio.NEW_ENGINE,
            }
            if "--format" in cmd:
                return json.dumps(labels)
            return json.dumps([{"Driver": "local", "Labels": labels}])
        if cmd == ("volume", "rm", COPY):
            self.copy_exists = False
            self.free = 2 ** 31
        if cmd[:2] == ("container", "ls"):
            if "volume=" + COPY in cmd:
                return "live" if "--no-trunc" in cmd else self.copy_users
            return self.users
        if cmd[0] == "exec":
            return f"1024 /data\n{self.free}"
        if cmd[0] == "create":
            return "live"
        return ""

    def run_upgrade(self):
        aio.upgrade(self.args, self.manifest, "image")

    def previous_upgrade(self):
        """Model the two containers and immutable volume labels left by the v0.8.1 installer."""
        prior = container(PRIOR, NAME + "-data", "exited")
        active = container(NAME, LEGACY)
        active["Config"]["Labels"][aio.UPGRADE_FROM] = prior["Id"]
        self.volume_labels[aio.RELEASE] = "v0.8.0"
        self.copy_owner = active["Id"]
        self.legacy_labels = aio.upgrade_labels(NAME, prior["Id"], TARGET)
        self.containers = {PRIOR: prior, NAME: active}
        self.info.side_effect = self.containers.get

        def docker(*args):
            result = self.docker(*args)
            if args[1:3] == ("volume", "ls"):
                return "\n".join((NAME + "-data", LEGACY, result))
            if args[1:3] == ("volume", "inspect") and args[-1] == LEGACY:
                return json.dumps([{"Driver": "local", "Labels": self.legacy_labels}])
            if args[1:3] == ("container", "ls") and "volume=" + LEGACY in args:
                return active["Id"]
            return result

        self.output.side_effect = docker
        return active

    def test_completed_upgrade_uses_only_the_current_source_and_keeps_both_backups(self):
        active = self.previous_upgrade()

        def stopped(original):
            self.assertEqual(original, active["Id"])
            active["State"].update(Running=False, Status="exited")
            self.containers[NAME + "-upgrading"] = self.containers.pop(NAME)

        self.stop.side_effect = stopped
        self.run_upgrade()
        self.assertEqual(self.migrate.call_args.args[:4], (NAME, active["Id"], LEGACY, active["Image"]))
        commit = ("rename", active["Id"], CHAIN_BACKUP)
        self.assertLess(self.commands.index(commit), self.commands.index(("start", "live")))
        self.assertFalse(any(SOURCE in c or ("rm" in c and LEGACY in c) for c in self.commands))

    def test_interrupted_second_upgrade_restores_v081_without_discarding_either_old_volume(self):
        active = self.previous_upgrade()
        active["State"].update(Running=False, Status="exited")
        self.containers[NAME + "-upgrading"] = active
        live = container(NAME, COPY, "created")
        live["Id"] = "c" * 64
        live["Config"]["Labels"][aio.UPGRADE_FROM] = active["Id"]
        self.containers[NAME] = live
        self.copy_exists = True
        aio.recover_upgrade(NAME, PLATFORM, 60)
        self.assertIn(("container", "rm", live["Id"]), self.commands)
        self.assertIn(("volume", "rm", COPY), self.commands)
        self.assertIn(("start", active["Id"]), self.commands)
        self.assertEqual(self.commands[-1], ("rename", active["Id"], NAME))
        self.assertFalse(any(SOURCE in c or ("rm" in c and LEGACY in c) for c in self.commands))

    def test_unfinished_physical_upgrade_is_never_cleaned_up_by_logical_recovery(self):
        self.previous_upgrade()
        self.containers[NAME + "-upgrading"] = self.containers.pop(PRIOR)
        self.containers[NAME]["State"].update(Running=False, Status="created")
        with self.assertRaises(ValueError):
            aio.recover_upgrade(NAME, PLATFORM, 60)
        self.assertFalse(any("rm" in c or c[0] in ("start", "stop", "rename") for c in self.commands))

    def test_retired_previous_backup_still_requires_the_active_origin_labels(self):
        active = self.previous_upgrade()
        del self.containers[PRIOR]
        aio.check_legacy_source(NAME, active, [LEGACY])
        self.legacy_labels[aio.UPGRADE_FROM] = "e" * 64
        with self.assertRaisesRegex(ValueError, "disagree"):
            aio.check_legacy_source(NAME, active, [LEGACY])

    def test_committed_chain_only_resumes_or_recreates_the_latest_volume(self):
        active = self.previous_upgrade()
        active["State"].update(Running=False, Status="exited")
        self.containers[CHAIN_BACKUP] = active
        live = container(NAME, COPY, "exited")
        live["Id"] = "c" * 64
        live["Config"]["Labels"][aio.UPGRADE_FROM] = active["Id"]
        self.containers[NAME] = live
        self.copy_exists = True
        aio.recover_upgrade(NAME, PLATFORM, 60)
        self.assertEqual([c for c in self.commands if c[0] == "start"], [("start", live["Id"])])
        del self.containers[NAME]
        self.assertEqual(aio.instance_volume(NAME), COPY)
        self.copy_owner = SOURCE
        with self.assertRaisesRegex(ValueError, "stale backup"):
            aio.instance_volume(NAME)
        self.copy_exists = False
        with self.assertRaisesRegex(ValueError, "stale backup"):
            aio.instance_volume(NAME)

    def test_mixed_or_unfinished_prior_upgrade_is_refused_without_mutation(self):
        for fault in ("mount", "origin", "release", "engine", "missing", "running", "pending", "committed"):
            with self.subTest(fault=fault):
                active = self.previous_upgrade()
                if fault == "mount":
                    active["Mounts"][0]["Name"] = NAME + "-data"
                elif fault == "origin":
                    active["Config"]["Labels"][aio.UPGRADE_FROM] = "f" * 64
                elif fault == "release":
                    self.legacy_labels[aio.RELEASE] = "v0.8.0"
                elif fault == "engine":
                    self.legacy_labels[aio.SEEKDB] = aio.NEW_ENGINE
                elif fault == "missing":
                    del self.containers[PRIOR]
                elif fault == "running":
                    self.containers[PRIOR]["State"].update(Status="running", Running=True)
                elif fault == "pending":
                    self.containers[NAME + "-upgrading"] = self.containers[PRIOR]
                else:
                    self.containers[CHAIN_BACKUP] = active
                with self.assertRaises(ValueError):
                    self.run_upgrade()
                self.stop.assert_not_called()
                self.assertFalse(any(c[0] in ("rename", "start", "create") or "rm" in c for c in self.commands))

    def test_preflight_fails_before_any_disruption(self):
        for change in ("disk", "owner", "unknown release", "restart", "auto remove", "shared", "identity", "ports"):
            with self.subTest(change=change):
                self.free = 0 if change == "disk" else 2 ** 31
                self.volume_labels = {aio.OWNER: "other" if change == "owner" else NAME,
                                      aio.RELEASE: "v0.7.0" if change == "unknown release" else "v0.8.0"}
                self.source["HostConfig"]["RestartPolicy"]["Name"] = "always" if change == "restart" else "no"
                self.source["HostConfig"]["AutoRemove"] = change == "auto remove"
                self.users = SOURCE + "\nextra" if change == "shared" else SOURCE
                self.manifest["source_candidate"]["build_id"] = "2.2" if change == "identity" else "1.1"
                if change == "ports":
                    self.source["HostConfig"]["PortBindings"]["5174/tcp"][0]["HostIp"] = "0.0.0.0"
                with self.assertRaises(ValueError):
                    self.run_upgrade()
                self.stop.assert_not_called()
                self.assertFalse(any(c[0] in ("rename", "start", "create") for c in self.commands))

    def test_unpublished_migration_failure_recovers_without_starting_target(self):
        self.migrate.side_effect = ValueError("migration")
        recovery = self.mock("recover_upgrade")
        with self.assertRaisesRegex(ValueError, "migration"):
            self.run_upgrade()
        recovery.assert_called_once_with(NAME, PLATFORM, 60)
        self.stage.assert_not_called()
        self.assertNotIn(("start", "live"), self.commands)

    def test_wrong_engine_or_existing_destination_blocks_before_stopping(self):
        for old, new, occupied in (("unknown", aio.NEW_ENGINE, False), (aio.OLD_ENGINE, aio.OLD_ENGINE, False),
                                   (aio.OLD_ENGINE, aio.NEW_ENGINE, True)):
            with self.subTest(old=old, new=new, occupied=occupied):
                self.engine.side_effect = [old, new]
                self.copy_exists = occupied
                with self.assertRaisesRegex(ValueError, "Reserved volume" if occupied else "pylibseekdb"):
                    self.run_upgrade()
                self.stop.assert_not_called()
                self.migrate.assert_not_called()
                self.assertFalse(any(c[0] == "rename" or "rm" in c for c in self.commands))

    def test_interrupted_import_releases_owned_scratch_before_original_restart(self):
        labels = aio.upgrade_labels(NAME, SOURCE, TARGET)
        containers = {"personal-upgrading": container("personal-upgrading", "personal-data", "exited")}
        for step in ("copy", "export", "import"):
            containers[NAME + "-upgrade-" + step] = {"Id": step, "Config": {"Labels": labels}}
        self.info.side_effect = containers.get
        volumes = [NAME + "-upgrade-work", NAME + "-upgrade-dump", COPY]

        def docker(*args):
            result = self.docker(*args)
            if args[1:3] == ("volume", "ls"):
                return "\n".join(volumes)
            if args[1:3] == ("container", "ls") and "--no-trunc" not in args:
                return ""
            return result

        self.output.side_effect = docker
        aio.recover_upgrade(NAME, PLATFORM, 60)
        for resource in volumes:
            removal = self.commands.index(("volume", "rm", resource))
            self.assertLess(self.commands.index(("container", "rm", "--force", "import")), removal)
            self.assertLess(removal, self.commands.index(("start", SOURCE)))
        self.assertNotIn(("volume", "rm", NAME + "-data"), self.commands)

    def test_migration_exhausts_space_after_preflight(self):
        def fill_disk(*args):
            self.free, self.copy_exists = 0, True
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
        removal = self.commands.index(("volume", "rm", COPY))
        self.assertLess(self.commands.index(("container", "rm", "--force", "copy")), removal)
        self.assertLess(removal, self.commands.index(("start", SOURCE)))
        self.assertNotIn(("volume", "rm", "personal-data"), self.commands)
        self.assertEqual(self.commands[-1], ("rename", SOURCE, NAME))

    def test_recovery_preserves_foreign_and_in_use_copies(self):
        self.info.side_effect = {"personal-upgrading": container(
            "personal-upgrading", "personal-data", "exited")}.get
        for owner, users in (("c" * 64, ""), (SOURCE, "other-container")):
            with self.subTest(owner=owner, users=users):
                self.copy_exists, self.copy_owner, self.copy_users = True, owner, users
                with self.assertRaises(ValueError):
                    aio.recover_upgrade(NAME, PLATFORM, 20)
                self.assertFalse(any("rm" in c or c[0] in ("start", "rename") for c in self.commands))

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
        self.assertIn("type=volume,source=personal-data-seekdb-1-4-1,target=/data", create)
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

    def test_recover_while_docker_stop_still_pending(self):
        self.info.side_effect = lambda n: self.source if n == "personal-upgrading" else None
        aio.recover_upgrade(NAME, PLATFORM, 20)
        self.assertLess(self.commands.index(("stop", "--time", "120", SOURCE)), self.commands.index(("start", SOURCE)))
        self.wait.assert_called_once_with(SOURCE, "personal-upgrading", 300)
        self.assertEqual(self.commands[-1], ("rename", SOURCE, NAME))

    def test_restart_failure_keeps_recovery_marker_and_names_the_command(self):
        self.info.side_effect = {"personal-upgrading": container(
            "personal-upgrading", "personal-data", "exited")}.get
        self.copy_exists = True

        def fail_start(*args):
            result = self.docker(*args)
            if args[1:] == ("start", SOURCE):
                raise subprocess.CalledProcessError(1, "docker start")
            return result

        self.output.side_effect = fail_start
        with self.assertRaisesRegex(ValueError, "original ports.*--recover-upgrade --name personal"):
            aio.recover_upgrade(NAME, PLATFORM, 20)
        self.assertEqual(self.output.call_args.args, ("docker", "start", SOURCE))
        self.assertFalse(self.copy_exists)
        self.assertNotIn(("rename", SOURCE, NAME), self.commands)
        self.output.side_effect = self.docker
        aio.recover_upgrade(NAME, PLATFORM, 20)
        self.assertEqual(self.commands.count(("volume", "rm", COPY)), 1)
        self.assertEqual(self.commands[-1], ("rename", SOURCE, NAME))

    def test_recovery_keeps_the_committed_copy_after_new_writes(self):
        self.copy_exists = True
        live = container(NAME, COPY, "exited")
        live["Config"]["Labels"][aio.UPGRADE_FROM] = SOURCE
        self.info.side_effect = {NAME: live, "personal-before-upgrade": container(
            "personal-before-upgrade", "personal-data", "exited")}.get
        aio.recover_upgrade(NAME, PLATFORM, 20)
        self.assertIn(("start", live["Id"]), self.commands)
        self.assertNotIn(("start", SOURCE), self.commands)
        self.assertFalse(any("rm" in c for c in self.commands))

    def test_recovery_refuses_running_target_or_foreign_helper(self):
        self.copy_exists = True
        live = container(NAME, COPY)
        live["Config"]["Labels"][aio.UPGRADE_FROM] = SOURCE
        self.info.side_effect = {"personal-upgrading": self.source, NAME: live}.get
        with self.assertRaisesRegex(ValueError, "already have accepted writes"):
            aio.recover_upgrade(NAME, PLATFORM, 20)
        for suffix in aio.UPGRADE_HELPERS:
            with self.subTest(suffix=suffix):
                foreign = container(NAME + suffix, COPY)
                self.info.side_effect = {"personal-upgrading": self.source, NAME + suffix: foreign}.get
                with self.assertRaisesRegex(ValueError, "helper belonging to another upgrade"):
                    aio.recover_upgrade(NAME, PLATFORM, 20)
        self.assertFalse(any("rm" in c or c[0] == "start" for c in self.commands))

    def test_missing_committed_volume_cannot_fall_back_to_backup(self):
        self.info.side_effect = {"personal-before-upgrade": self.source}.get
        with self.assertRaisesRegex(ValueError, "stale backup"):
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

    def test_existing_source_volume_still_requires_its_own_release(self):
        with patch.object(aio, "output", side_effect=["personal-data", json.dumps({
                aio.OWNER: NAME, aio.RELEASE: "v0.7.1"})]):
            with self.assertRaisesRegex(ValueError, "different All-in-One release"):
                aio.verify_resource("volume", "personal-data", {aio.OWNER: NAME, aio.RELEASE: TARGET})
