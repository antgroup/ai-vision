import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from daily import PUBLIC_REPOSITORY, candidate, file_digest, package, stage_export, stage_metadata, validate_payload


def exported(*entries):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as writer:
        for name, data in entries:
            member = tarfile.TarInfo(name)
            if isinstance(data, str):
                member.type = tarfile.SYMTYPE
                member.linkname = data
                writer.addfile(member)
            else:
                member.size = len(data)
                member.mode = 0o755
                writer.addfile(member, io.BytesIO(data))
    stream.seek(0)
    return stream


class DailyPayloadTests(unittest.TestCase):
    def test_frozen_stable_and_rc_assets_can_build_personal_edition(self):
        source = "a" * 40
        acceptance = {"phase": "base"}
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            receipt = root / "acceptance.json"
            receipt.write_text(json.dumps(acceptance))
            for channel, version in (("stable", "0.6.0"), ("rc", "0.6.0-rc.1")):
                with self.subTest(channel=channel):
                    manifest = {"channel": channel, "product_version": version, "release_tag": f"v{version}",
                                "source_sha": source, "build_id": "31.2", "personal_edition": True}
                    (root / "release-manifest.json").write_text(json.dumps(manifest))
                    with patch("daily.verify_frozen") as verify:
                        self.assertEqual(candidate(root, receipt, expected_source=source), (manifest, acceptance))
                        verify.assert_called_once_with(root, acceptance, repository=PUBLIC_REPOSITORY,
                                                       source_sha=source, build_id="31.2", base_only=True)

    def test_package_marks_bundles_incompatible_with_the_published_installer(self):
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            cli = root / "aiv-linux-x64.tar.gz"
            elf = b"\x7fELF\x02\x01\x01" + b"\x00" * 11 + b"\x3e\x00"
            with tarfile.open(cli, "w:gz") as bundle:
                member = tarfile.TarInfo("aiv")
                member.size = len(elf)
                bundle.addfile(member, io.BytesIO(elf))
            image = root / "image.tar.gz"
            image.write_bytes(b"image")
            acceptance = {"assets": {cli.name: {"size": cli.stat().st_size, "sha256": file_digest(cli)}}}
            receipt = {"platform": "linux/amd64", "archive_bytes": 5, "archive_sha256": file_digest(image),
                       "image_id": "sha256:" + "a" * 64, "image_tag": "aiv-all-in-one:fixture"}
            manifest = {"product_version": "0.8.2", "source_repository": PUBLIC_REPOSITORY,
                        "source_sha": "a" * 40, "release_tag": "v0.8.2", "build_id": "31.2"}
            package(root, manifest, acceptance, image, receipt, root / "out")
            written = json.loads((root / "out/all-in-one-manifest.json").read_text())
            self.assertEqual(written["schema_version"], 2)

    def test_backend_relocates_its_entrypoint_and_never_materializes_archive_symlinks(self):
        with tempfile.TemporaryDirectory() as temporary:
            rootfs = Path(temporary)
            with exported(
                ("app/manage.py", b"manage code"),
                ("app/docker-entrypoint.sh", b"ignored source duplicate"),
                ("app/.venv/bin/python", "/usr/local/bin/python3.11"),
                ("app/.venv/bin/python3", "python"),
                ("app/.venv/lib64", "lib"),
                ("usr/local/bin/docker-entrypoint.sh", b"#!/bin/bash\ncd /app\nexec python manage.py\n"),
                ("etc/passwd", b"unrelated"),
            ) as stream:
                stage_export(stream, rootfs, "aivision-be")
            validate_payload(rootfs, "aivision-be")
            backend = rootfs / "opt/aivision/backend"
            self.assertEqual((backend / "manage.py").read_bytes(), b"manage code")
            self.assertIn(b"\ncd /opt/aivision/backend\n", (backend / "docker-entrypoint.sh").read_bytes())
            self.assertFalse((backend / ".venv").exists())
            self.assertFalse((rootfs / "etc/passwd").exists())

    def test_unexpected_source_links_do_not_cross_the_staging_boundary(self):
        for name, link in (("app/a.py", "../../somewhere"), ("app/.venv/bin/python", "/tmp/python")):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                with exported((name, link)) as stream, self.assertRaisesRegex(ValueError, "unexpected candidate image member"):
                    stage_export(stream, Path(temporary), "aivision-be")

    def test_incomplete_lifecycle_payload_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary, self.assertRaisesRegex(ValueError, "AgentLens"):
            validate_payload(Path(temporary), "agentlens")

    def test_observed_backend_build_must_match_qualified_manifest_before_staging(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rootfs = root / "rootfs"
            metadata = rootfs / "opt/aivision/backend/aivision_backend/build-info.json"
            metadata.parent.mkdir(parents=True)
            observed = {"build_id": "42.1"}
            metadata.write_text(json.dumps(observed))
            manifest = {"component_builds": {"aivision-be": observed}}
            accepted = root / "release-manifest.json"
            accepted.write_text(json.dumps(manifest))

            stage_metadata(rootfs, root, manifest)
            self.assertEqual((rootfs / "etc/aivision/build-info.json").read_bytes(), metadata.read_bytes())
            self.assertEqual((rootfs / "etc/aivision/release-manifest.json").read_bytes(), accepted.read_bytes())

            metadata.write_text(json.dumps({"build_id": "41.1"}))
            with self.assertRaisesRegex(ValueError, "differs from the frozen candidate"):
                stage_metadata(rootfs, root, manifest)
