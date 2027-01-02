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


def docker_save(config_bytes, path="config.json"):
    data = io.BytesIO()
    manifest = [{"Config": path, "RepoTags": [TAG], "Layers": []}]
    with tarfile.open(fileobj=data, mode="w") as saved:
        for name, content in (("manifest.json", json.dumps(manifest).encode()), (path, config_bytes)):
            member = tarfile.TarInfo(name)
            member.size = len(content)
            saved.addfile(member, io.BytesIO(content))
    data.seek(0)
    return data


class BuildArchiveIdentityTest(unittest.TestCase):
    def test_containerd_reads_the_config_from_the_immutable_descriptor(self):
        descriptor = "sha256:" + "a" * 64
        inspected = {"Id": descriptor, "Descriptor": {"digest": descriptor},
                     "Os": "linux", "Architecture": "arm64",
                     "RootFS": {"Layers": list(PLATFORM["base_layers"])}}
        payload = config("candidate")
        digest = hashlib.sha256(payload).hexdigest()
        with patch.object(build.subprocess, "check_output", return_value=json.dumps([inspected])), \
                patch.object(build.subprocess, "Popen") as save:
            child = save.return_value.__enter__.return_value
            child.wait.return_value = 0
            child.stdout = docker_save(payload, "blobs/sha256/" + digest)
            self.assertEqual(build.inspect_image(TAG)["Id"], "sha256:" + digest)
            save.assert_called_once_with(["docker", "image", "save", descriptor], stdout=build.subprocess.PIPE)
            child.stdout = docker_save(config("changed"), "blobs/sha256/" + digest)
            with self.assertRaisesRegex(ValueError, "config"):
                build.inspect_image(TAG)
            child.stdout = docker_save(payload, "blobs/sha256/" + digest)
            child.wait.return_value = 1
            with self.assertRaisesRegex(ValueError, "save failed"):
                build.inspect_image(TAG)

    def test_classic_store_uses_the_config_without_an_extra_export(self):
        image = {"Id": "sha256:" + "b" * 64}
        with patch.object(build.subprocess, "check_output", return_value=json.dumps([image])), \
                patch.object(build.subprocess, "Popen") as save:
            self.assertEqual(build.inspect_image(TAG), image)
            save.assert_not_called()

    def test_daily_exports_only_the_validated_immutable_reference(self):
        reference = "example.org/backend@sha256:" + "a" * 64
        digest = "sha256:" + "b" * 64
        images = {"aivision-be": {"reference": reference, "config_id": digest}}
        layers = list(PLATFORM["base_layers"])
        image = {"Id": digest, "Os": "linux", "Architecture": "arm64", "RootFS": {"Layers": layers}}
        with patch.object(build, "inspect_image", return_value=image) as inspect:
            self.assertEqual(build.local_sources(images, "arm64", layers), {"aivision-be": reference})
            inspect.assert_called_once_with(reference)
            with self.assertRaisesRegex(ValueError, "pinned Python"):
                build.local_sources(images, "arm64", ["different-layer"])
            with self.assertRaisesRegex(ValueError, "candidate platform"):
                build.local_sources(images, "amd64", layers)
            inspect.return_value = {**image, "Id": "sha256:" + "c" * 64}
            with self.assertRaisesRegex(ValueError, "candidate platform"):
                build.local_sources(images, "arm64", layers)
            self.assertEqual(inspect.call_count, 4)
        missing = build.subprocess.CalledProcessError(1, ["docker", "image", "inspect", reference])
        with patch.object(build, "inspect_image", side_effect=[missing, image]) as inspect:
            self.assertEqual(build.local_sources(images, "arm64", layers), {"aivision-be": digest})
            inspect.assert_called_with(digest)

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


if __name__ == "__main__":
    unittest.main()
