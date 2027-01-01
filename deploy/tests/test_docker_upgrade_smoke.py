"""Checks of the `aiv upgrade` drill that need no Docker daemon."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import docker_upgrade_smoke as drill


class DockerUpgradeSmokeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def restaged(self):
        published = self.root / 'published'
        published.mkdir()
        (published / 'release-manifest.json').write_text('{"product_version": "9.9.9"}\n')
        (published / 'release-images.vars.yaml').write_text('# public\nBE_IMAGE: "backend@sha256:1"\n')
        cli = self.root / 'aiv'
        cli.write_bytes(b'target CLI')
        drill.restage(published, cli, self.root / 'restaged')
        return published, self.root / 'restaged'

    def test_restaging_replaces_only_the_cli(self):
        published, bundle = self.restaged()
        for name in drill.BUNDLE[1:3]:
            self.assertEqual((published / name).read_bytes(), (bundle / name).read_bytes())
        manifest, values = drill.open_bundle(bundle, self.root / 'extracted')
        self.assertEqual((manifest, values), ({'product_version': '9.9.9'}, {'BE_IMAGE': 'backend@sha256:1'}))
        self.assertEqual((self.root / 'extracted').read_bytes(), b'target CLI')

    def test_a_changed_bundle_is_not_opened(self):
        _, bundle = self.restaged()
        (bundle / 'release-manifest.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch for release-manifest.json'):
            drill.open_bundle(bundle, self.root / 'extracted')

    def test_private_settings_ignore_only_release_variables(self):
        runner = object.__new__(drill.Drill)
        runner.state = self.root

        def digest(**settings):
            (self.root / 'vars.json').write_text(json.dumps({'FE_PORT': '1', 'BE_IMAGE': 'old', **settings}))
            return runner.private_settings()

        self.assertEqual(digest(), digest(BE_IMAGE='new', **{drill.IDENTITY: 'new'}))
        self.assertEqual(digest(), hashlib.sha256(b'{"FE_PORT": "1"}').hexdigest())
        for changed in ({'FE_PORT': '2'}, {'OB_IMAGE': 'new'}):
            self.assertNotEqual(digest(), digest(**changed))


if __name__ == '__main__':
    unittest.main()
