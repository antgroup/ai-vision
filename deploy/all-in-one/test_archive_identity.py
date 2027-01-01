"""Verify that a saved image still matches the identity recorded in its receipt."""

import argparse
import hashlib
import importlib.util
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("all_in_one_build", Path(__file__).with_name("build.py"))
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


TAG = "aiv-all-in-one:test"
PLATFORM = build.PLATFORMS["arm64"]


def config(marker):
    return json.dumps({
        "os": "linux",
        "architecture": "arm64",
        "rootfs": {"diff_ids": list(PLATFORM["base_layers"])},
        "marker": marker,
    }).encode()


def docker_save(config_bytes):
    data = io.BytesIO()
    manifest = [{"Config": "config.json", "RepoTags": [TAG], "Layers": []}]
    with tarfile.open(fileobj=data, mode="w") as saved:
        for name, content in (("manifest.json", json.dumps(manifest).encode()), ("config.json", config_bytes)):
            member = tarfile.TarInfo(name)
            member.size = len(content)
            saved.addfile(member, io.BytesIO(content))
    data.seek(0)
    return data


class BuildArchiveIdentityTest(unittest.TestCase):
    def test_build_rejects_archive_after_tag_changes(self):
        inspected_config = config("inspected")
        image = {
            "Id": "sha256:" + hashlib.sha256(inspected_config).hexdigest(),
            "Os": "linux", "Architecture": "arm64", "Size": 1024,
            "RootFS": {"Layers": list(PLATFORM["base_layers"])},
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            context = root / "context"
            context.mkdir()
            (context / build.RECEIPT).write_text("{}", encoding="utf-8")
            output = root / "image.tar.gz"
            receipt = output.with_name(output.name + ".json")
            args = argparse.Namespace(context=context, archive=output, tag=f"docker.io/library/{TAG}", base=None)
            with (
                patch.object(build, "verify_context", return_value=("arm64", {})),
                patch.object(build, "inspect_image", return_value=image),
                patch.object(build.subprocess, "run"),
                patch.object(build.subprocess, "Popen") as save,
            ):
                child = save.return_value.__enter__.return_value
                child.wait.return_value = 0
                child.stdout = docker_save(config("replacement"))
                with self.assertRaisesRegex(ValueError, "does not match the inspected image ID"):
                    build.build(args)
                self.assertFalse(output.exists())
                self.assertFalse(receipt.exists())
                self.assertEqual(set(root.iterdir()), {context})

                child.stdout = docker_save(inspected_config)
                build.build(args)
                saved = json.loads(receipt.read_text())
                self.assertEqual(saved["image_id"], image["Id"])
                self.assertEqual(saved["image_tag"], TAG)
                self.assertEqual(saved["archive_sha256"], build.sha256(output))
                save.assert_called_with(["docker", "image", "save", args.tag], stdout=build.subprocess.PIPE)


class CandidateMigrationTests(unittest.TestCase):
    def test_candidate_and_audited_prototype_use_distinct_engine_pins(self):
        for arch, machine, digest in (
            ("amd64", "x86_64", "8725a0ebb139a89c184340c84f79f210c9a7c4b32e4daa676129a42ee8b09335"),
            ("arm64", "aarch64", "9401aaa9b20b2cbb51736afa4ebe0b79372a97350330a39d8dd1d37d5490d36f"),
        ):
            with self.subTest(architecture=arch):
                suffix = f"cp311-cp311-manylinux_2_28_{machine}.whl"
                candidate = build.PLATFORMS[arch]["wheels"]
                prototype = build.PROTOTYPE_WHEELS[arch]
                self.assertEqual(candidate[f"pylibseekdb-1.4.1.post3-{suffix}"], digest)
                self.assertIn(f"pylibseekdb-1.4.0.post2-{suffix}", prototype)
                self.assertEqual(set(candidate) & set(prototype), {"pymysql-1.1.2-py3-none-any.whl"})

    def test_prepare_daily_embeds_and_rechecks_the_exact_migration_helper(self):
        import daily

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            platform = build.PLATFORMS["amd64"]
            wheel, pymysql = [root / name for name in platform["wheels"]]
            for path in (wheel, pymysql):
                path.write_text(path.name)
            hashes = {path.name: build.sha256(path) for path in (wheel, pymysql)}
            manifest = {"source_repository": daily.PUBLIC_REPOSITORY, "source_sha": "a" * 40,
                        "release_tag": "v0.8.1", "product_version": "0.8.1", "build_id": "31.2"}
            accepted = {"assets": {"release-manifest.json": {"sha256": "b" * 64}}}
            acceptance = root / "acceptance.json"
            acceptance.write_text(json.dumps(accepted))
            base = {"Id": "base", "Os": "linux", "Architecture": "amd64",
                    "RepoDigests": [daily.BASE], "RootFS": {"Layers": ["layer"]}}
            binary = root / "launcher"
            binary.write_bytes((b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x02\x00" + platform["elf_machine"]).ljust(64, b"\0"))
            context = root / "context"
            args = argparse.Namespace(daily_assets=root, acceptance=acceptance, architecture="amd64",
                                      context=context, wheel=wheel, pymysql_wheel=pymysql, base=daily.BASE,
                                      supervisor=binary, db_owner=binary)
            with (
                patch.dict(platform, wheels=hashes),
                patch.object(build, "preparation_source", return_value=manifest["source_sha"]),
                patch.object(build, "inspect_image", return_value=base),
                patch.object(daily, "candidate", return_value=({**manifest, "images": {}}, accepted)),
                patch.object(daily, "image_configs", return_value={}),
                patch.object(daily, "stage_images", side_effect=lambda fs, _: (fs / "opt").mkdir(parents=True)),
                patch.object(daily, "stage_metadata"),
            ):
                build.prepare_daily(args)
                _, receipt = build.verify_context(context)
                self.assertEqual(receipt["source_candidate"], manifest)
                self.assertEqual(receipt["wheel_sha256"], hashes)
                self.assertIn("COPY rootfs/ /", (context / "Dockerfile").read_text().splitlines())
                helper = context / "rootfs/opt/seekdb_migrate.py"
                self.assertEqual(helper.read_bytes(), Path(__file__).with_name("seekdb_migrate.py").read_bytes())
                self.assertEqual(receipt["files"]["rootfs/opt/seekdb_migrate.py"]["mode"], 0o444)

                # A stale helper must fail even if the context inventory is regenerated.
                helper.chmod(0o644)
                helper.write_text("# previous checkout")
                helper.chmod(0o444)
                receipt["files"] = build.inventory(context)
                build.write_json(context / build.RECEIPT, receipt)
                with self.assertRaisesRegex(ValueError, "seekdb_migrate.py"):
                    build.verify_context(context)


if __name__ == "__main__":
    unittest.main()
