"""Exercise native hook reuse with Git history and bounded fixture archives."""

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import tarfile
import unittest
from unittest.mock import patch

import release_hooks as hooks
import release_reuse
import test_release
import test_release_reuse
from product_registry import PUBLIC_REPOSITORY
from release_publish import validate_bundle


def plugin_archive(path, *, minimum=11, corrupt=None, node=b"portable"):
    members = {"opencode/1.0.0/plugin.tgz": node}
    for agent, binary in hooks.HOOKS.items():
        downloads = []
        targets = sorted(hooks.TARGETS) + ([("windows", "x64")] if agent == "codex" else [])
        for system, arch in targets:
            suffix = ".exe" if system == "windows" else ""
            name = f"{binary}-1.0.0-{system}-{arch}{suffix}"
            data = name.encode()
            if (system, arch) == ("darwin", "arm64"):
                data = struct.pack("<8I6I", 0xFEEDFACF, 0x0100000C, 0, 2, 1, 24, 0, 0,
                                   0x32, 24, 1, minimum << 16, 0, 0)
            downloads.append(dict(platform=system, arch=arch, filename=name,
                                  target_filename=binary + suffix, collection_modes=["full", "privacy"],
                                  sha256=hashlib.sha256(data).hexdigest()))
            members[f"{agent}/1.0.0/{name}"] = data
        members[f"{agent}/latest.json"] = json.dumps(dict(version="1.0.0", downloads=downloads)).encode()
    if corrupt:
        corrupt(members)
    with tarfile.open(path, "w:gz") as archive:
        for name, payload in members.items():
            info = tarfile.TarInfo("./" + name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))


class HookReuseTests(unittest.TestCase):
    def setUp(self):
        repo = test_release_reuse.ReuseTests()
        repo.setUp()
        self.addCleanup(repo.doCleanups)
        self.repo = repo
        self.root = repo.root
        self.catalog = self.root / hooks.PLUGINS / "agents.json"
        self.catalog.parent.mkdir(parents=True)
        shutil.copyfile(test_release_reuse.ROOT / hooks.PLUGINS / "agents.json", self.catalog)
        repo.commit()
        self.origin = repo.sha()
        self.archive = repo.directory.parent / hooks.ARCHIVE
        self.output = repo.directory.parent / "fragment"
        plugin_archive(self.archive)
        self.build = dict(source_sha=self.origin, context_sha256=hooks.context(self.root, self.origin),
                          build_id="112.3")
        self.prior = dict(release_tag="v0.8.0", source_sha=self.origin,
                          rust_hooks=hooks.receipt(self.archive, self.build))
        # The only external command simulated here is the Release download.
        fake = repo.directory.parent / "gh"
        fake.write_text('#!/bin/sh\nset -eu\ntest "$1 $2 $3" = "release download v0.8.0"\n'
                        'test "$5" = antgroup/ai-vision\ntest "$7" = plugin-dist.tar.gz\n'
                        'cp "$ARCHIVE" "${9}/plugin-dist.tar.gz"\n')
        fake.chmod(0o755)
        env = patch.dict(os.environ, PATH=str(fake.parent) + os.pathsep + os.environ["PATH"],
                         ARCHIVE=str(self.archive))
        env.start()
        self.addCleanup(env.stop)

    def plan(self):
        plan = dict(source_sha=self.repo.sha(), build_id="234.1", tier="release")
        return hooks.plan_hooks(self.root, plan, self.prior, self.output, PUBLIC_REPOSITORY)

    def test_two_hops_keep_original_build_and_only_stage_rust_hooks(self):
        catalog = json.loads(self.catalog.read_text())
        catalog[0]["pilot"] = {"agent_id": "renamed"}
        self.catalog.write_text(json.dumps(catalog))
        self.repo.commit()
        first = self.plan()
        self.assertEqual(len(first["files"]), 13)
        self.assertEqual({p.name for p in self.output.iterdir()}, set(hooks.HOOKS))
        for name, digest in first["files"].items():
            self.assertEqual(hashlib.sha256((self.output / name).read_bytes()).hexdigest(), digest)
        self.output = self.output.with_name("next")
        plugin_archive(self.archive, node=b"new Node build")
        self.prior.update(source_sha=self.repo.sha(), rust_hooks=hooks.receipt(self.archive, first))
        (self.root / "VERSION").write_text("0.9.0\n")
        self.repo.commit()
        self.assertEqual(self.plan(), dict(self.build, files=first["files"]))

    def test_build_inputs_invalidate_but_unrelated_changes_do_not(self):
        for name in (hooks.PLUGINS + "/codex/cdxhooks/Cargo.lock",
                     hooks.PLUGINS + "/agentic-otel-common/src/state.rs",
                     hooks.PLUGINS + "/scripts/build_plugins.py",
                     ".github/workflows/release-plugins.yml", ".cargo/config.toml",
                     "scripts/ci/check_macos_arm64_release.py"):
            with self.subTest(name=name):
                path = self.root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("changed")
                self.repo.commit()
                self.assertNotIn("files", self.plan())
                path.unlink()
                self.repo.commit()
                self.assertEqual(hooks.context(self.root, "HEAD"), self.build["context_sha256"])
        catalog = json.loads(self.catalog.read_text())
        catalog[0]["features"] = "different"
        self.catalog.write_text(json.dumps(catalog))
        self.repo.commit()
        self.assertNotIn("files", self.plan())
        self.assertFalse(self.output.exists())

    def test_legacy_and_higher_macos_floor_rebuild_without_staging(self):
        del self.prior["rust_hooks"]
        self.assertNotIn("files", self.plan())
        plugin_archive(self.archive, minimum=12)
        self.prior["rust_hooks"] = hooks.receipt(self.archive, self.build)
        self.assertNotIn("files", self.plan())
        self.assertFalse(self.output.exists())

    def test_archive_or_per_file_digest_mismatch_fails_closed(self):
        self.prior["rust_hooks"]["files"].clear()
        with self.assertRaisesRegex(ValueError, "hashes"):
            self.plan()
        self.archive.write_bytes(b"replaced")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.plan()
        self.assertFalse(self.output.exists())

    def test_malformed_fragments_and_wrong_merged_bytes_never_pass(self):
        for change in (
            lambda m: m.pop("codex/1.0.0/cdxhooks-1.0.0-windows-x64.exe"),
            lambda m: m.update({"kimi/1.0.0/kimihooks-1.0.0-linux-gnu-x64": b"replaced"}),
            lambda m: m.update({"codex/../escape": b"untrusted"}),
            lambda m: m.update({"codex/1.0.0/extra": b"unlisted"}),
        ):
            plugin_archive(self.archive, corrupt=change)
            with self.assertRaises(ValueError):
                hooks.read_hooks(self.archive)
        plugin_archive(self.archive, minimum=10)
        with self.assertRaisesRegex(ValueError, "merged"):
            hooks.receipt(self.archive, self.prior["rust_hooks"])

    def test_planner_marks_only_verified_fragments_for_upload(self):
        self.repo.write_plan("126", "10")
        output = self.output.with_name("output")
        argv = ["release_reuse.py", "prepare", "--root", str(self.root), "--directory",
                str(self.repo.directory), "--hooks-dir", str(self.output), "--release", "v0.8.0"]
        prior = dict(self.prior, source_repository=PUBLIC_REPOSITORY)
        with (patch.object(sys, "argv", argv),
              patch.dict(os.environ, GITHUB_REPOSITORY=PUBLIC_REPOSITORY, GITHUB_OUTPUT=str(output)),
              patch("release_reuse.published_manifest", return_value=prior)):
            release_reuse.main()
        plan = json.loads((self.repo.directory / "release-plan.json").read_text())
        self.assertIn("reuse_hooks=true", output.read_text())
        self.assertEqual(plan["rust_hooks"]["files"], prior["rust_hooks"]["files"])
        self.assertEqual(plan["rust_hooks"]["build_id"], "112.3")
        self.assertTrue((self.output / "codex/latest.json").is_file())

    def test_force_bypasses_release_lookup(self):
        self.repo.write_plan("126", "10")
        argv = ["release_reuse.py", "prepare", "--root", str(self.root), "--directory",
                str(self.repo.directory), "--hooks-dir", str(self.output), "--force"]
        output = self.output.with_name("output")
        with (patch.object(sys, "argv", argv),
              patch.dict(os.environ, GITHUB_REPOSITORY=PUBLIC_REPOSITORY, GITHUB_OUTPUT=str(output)),
              patch("release_reuse.latest_release") as latest, patch("release_reuse.published_manifest") as load):
            release_reuse.main()
        latest.assert_not_called()
        load.assert_not_called()
        self.assertIn("reuse_hooks=false", output.read_text())
        plan = json.loads((self.repo.directory / "release-plan.json").read_text())
        self.assertEqual(plan["rust_hooks"]["source_sha"], self.origin)
        self.assertNotIn("files", plan["rust_hooks"])


class HookPublicationTests(unittest.TestCase):
    def test_manifest_binds_verified_files_and_rejects_mixed_provenance(self):
        assets = test_release.AssetTests()
        assets.setUp()
        self.addCleanup(assets.doCleanups)
        directory = assets.directory
        plugin_archive(directory / hooks.ARCHIVE)
        identity = dict(source_sha=test_release.SHA, build_id="123.2", context_sha256="b" * 64)
        assets.plan["rust_hooks"] = identity
        (directory / "release-plan.json").write_text(json.dumps(assets.plan))
        assets.assemble()
        validate_bundle(directory, test_release.SHA, "123.2")
        manifest = json.loads((directory / "release-manifest.json").read_text())
        self.assertEqual(manifest["rust_hooks"], hooks.receipt(directory / hooks.ARCHIVE, identity))
        assets.plan["rust_hooks"]["build_id"] = "999.1"
        (directory / "release-plan.json").write_text(json.dumps(assets.plan))
        with self.assertRaisesRegex(ValueError, "provenance"):
            validate_bundle(directory, test_release.SHA, "123.2")
