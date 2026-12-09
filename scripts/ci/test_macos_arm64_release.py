"""The release checker keeps the CLI and Rust hook compatibility checks separate."""

from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest


CHECKER = Path(__file__).with_name("check_macos_arm64_release.py")


class MacOSReleaseTargetTests(unittest.TestCase):
    def check(self, major, minor=0, *, kind=None, cpu=0x0100000C, platform=1):
        version = major << 16 | minor << 8
        header = struct.pack("<8I", 0xFEEDFACF, cpu, 0, 2, 1, 24, 0, 0)
        command = struct.pack("<6I", 0x32, 24, platform, version, version, 0)
        args = [] if kind is None else ["--artifact", kind]
        with tempfile.TemporaryDirectory() as tmp:
            artifact = Path(tmp) / "binary"
            artifact.write_bytes(header + command)
            return subprocess.run(
                [sys.executable, str(CHECKER), *args, str(artifact)],
                capture_output=True,
                text=True,
                check=False,
            )

    def test_cli_accepts_macos_12_0_only_as_its_maximum(self):
        accepted = self.check(12, kind="cli")
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertIn("maximum 12.0", accepted.stdout)
        rejected = self.check(12, 1, kind="cli")
        self.assertEqual(rejected.returncode, 1)
        self.assertIn("12.1 exceeds 12.0", rejected.stderr)

    def test_hooks_keep_macos_11_0_default(self):
        self.assertEqual(self.check(11).returncode, 0)
        rejected = self.check(12)
        self.assertEqual(rejected.returncode, 1)
        self.assertIn("12.0 exceeds 11.0", rejected.stderr)

    def test_cli_still_requires_arm64_and_the_macos_platform(self):
        for kwargs in ({"cpu": 0x01000007}, {"platform": 2}):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.check(12, kind="cli", **kwargs).returncode, 1)
