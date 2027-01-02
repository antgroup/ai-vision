"""Exercise offline inputs and service evidence without contacting Docker."""

import base64
import hashlib
import io
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import docker_upgrade_smoke as drill


class DockerUpgradeSmokeTests(unittest.TestCase):
    def test_database_mirror_requires_the_same_official_digest(self):
        pin = "oceanbase/oceanbase-ce@sha256:" + "a" * 64
        self.assertEqual(drill.database_image(pin, None), pin)
        self.assertEqual(drill.database_image(pin, pin), pin)
        for registry in ("ghcr.io", "quay.io"):
            mirror = registry + "/" + pin
            self.assertEqual(drill.database_image(pin, mirror), mirror)
        for invalid in ("ghcr.io/" + pin[:-1] + "b", "untrusted.example/" + pin,
                        "quay.io/someone/oceanbase-ce@" + pin.partition("@")[2],
                        "ghcr.io/oceanbase/oceanbase-ce:latest"):
            with self.subTest(image=invalid), self.assertRaisesRegex(ValueError, "digest"):
                drill.database_image(pin, invalid)
        with self.assertRaisesRegex(ValueError, "digest"):
            drill.database_image("oceanbase/oceanbase-ce:latest", "ghcr.io/oceanbase/oceanbase-ce:latest")

    def test_checksums_bind_cli_archive_and_manifest_to_the_same_bundle(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = {"source_repository": "antgroup/ai-vision", "product_version": "0.7.1", "release_tag": "v0.7.1",
                        "databases": {"oceanbase": "ce"}, "images": dict(drill.IMAGE_VARS)}
            metadata = json.dumps(manifest).encode()
            (root / "release-manifest.json").write_bytes(metadata)
            values = {"OB_IMAGE": "ce", "OB_BACKEND": "oceanbase",
                      "AIVISION_RELEASE_MANIFEST_BASE64": base64.b64encode(metadata).decode()}
            values.update({name: name for name in drill.IMAGE_VARS.values()})
            variables = root / "release-images.vars.yaml"
            variables.write_text("".join(f"{k}: {json.dumps(v)}\n" for k, v in values.items()))
            binary = b"test binary"
            cli = root / "aiv-linux-x64.tar.gz"
            with tarfile.open(cli, "w:gz") as bundle:
                entry = tarfile.TarInfo("aiv")
                entry.size = len(binary)
                bundle.addfile(entry, io.BytesIO(binary))

            def checksums():
                (root / "SHA256SUMS").write_text("".join(
                    f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
                    for path in (cli, variables, root / "release-manifest.json")))

            checksums()
            self.assertEqual(drill.coordinates(root), (manifest, values, hashlib.sha256(binary).hexdigest()))
            variables.write_text(variables.read_text().replace('"ce"', '"unrelated"'))
            with self.assertRaisesRegex(ValueError, "checksum"):
                drill.coordinates(root)
            checksums()
            with self.assertRaisesRegex(ValueError, "publisher"):
                drill.coordinates(root)

    def test_retry_evidence_requires_all_six_start_times(self):
        starts = [f"{i} timestamp-{i}" for i in range(6)]
        smoke = SimpleNamespace(values=dict(zip(drill.CONTAINER_VARS, drill.COMPONENTS)),
                                run=lambda *_: SimpleNamespace(stdout="\n".join(starts)))
        result = drill.starts(smoke, "after")
        self.assertEqual(result, dict(zip(drill.COMPONENTS, starts)))
        starts.pop()
        with self.assertRaises(ValueError):
            drill.starts(smoke, "incomplete")
