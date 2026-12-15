"""Regression checks for immutable, complete registry copies and source selection."""

import copy
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import dockerhub_mirror as mirror
from image_source import GHCR, ROLES, image_pins, image_vars

INSTALLER_PATH = Path(__file__).resolve().parents[2] / 'deploy/all-in-one/install-all-in-one.py'
SPEC = importlib.util.spec_from_file_location('registry_installer', INSTALLER_PATH)
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


def product():
    return {'source_repository': 'antgroup/ai-vision', 'release_tag': 'v0.7.1', 'product_version': '0.7.1',
            'source_sha': 'a' * 40, 'build_id': '123.1',
            'images': {component: f'{GHCR}/{role}@sha256:' + str(i) * 64
                       for i, (component, (role, *_)) in enumerate(ROLES.items())}}


class ImageSourceTests(unittest.TestCase):
    def test_hub_and_ghcr_preserve_all_digests_and_both_aliases(self):
        manifest = product()
        original = copy.deepcopy(manifest)
        for source, root in [('dockerhub', 'docker.io/antaivision'), ('ghcr', GHCR)]:
            pins = image_pins(manifest, source)
            values = image_vars(manifest, source)
            self.assertEqual(len(pins), 5)
            for component, (role, legacy, current) in ROLES.items():
                self.assertEqual(pins[component], root + '/' + role + '@' + manifest['images'][component].split('@')[1])
                self.assertEqual(values[legacy], values[current])
        self.assertEqual(manifest, original)

    def test_rejects_missing_floating_or_foreign_images(self):
        for replacement in ('ghcr.io/antgroup/ai-vision/backend:0.7.1', 'example.invalid/backend@sha256:' + 'a' * 64):
            manifest = product()
            manifest['images']['aivision-be'] = replacement
            with self.assertRaises(ValueError):
                image_pins(manifest)
        manifest = product()
        del manifest['images']['agentlens']
        with self.assertRaises(ValueError):
            image_pins(manifest)

    def test_stable_aio_pull_is_bound_to_release_identity(self):
        manifest = {'release_tag': 'v0.7.1', 'platform': 'linux/arm64'}
        for source, prefix in [('dockerhub', 'docker.io/antaivision'), ('ghcr', GHCR)]:
            ref = prefix + '/all-in-one:0.7.1'
            with patch.object(installer.subprocess, 'run') as pull, patch.object(
                installer, 'verified_image', return_value='sha256:' + 'a' * 64,
            ) as verify:
                installer.pull_registry_image(manifest, source)
                pull.assert_called_once_with(['docker', 'pull', '--platform', 'linux/arm64', ref], check=True)
                verify.assert_called_once_with(manifest, reference=ref)
        with patch.object(installer.subprocess, 'run'), patch.object(
            installer, 'verified_image', side_effect=ValueError('wrong config'),
        ), self.assertRaisesRegex(ValueError, 'wrong config'):
            installer.pull_registry_image(manifest, 'dockerhub')

    def test_aio_digest_cannot_redirect_to_another_repository(self):
        with self.assertRaises(ValueError):
            installer.registry_image({'release_tag': 'v0.7.1'}, 'dockerhub', reference='evil/image@sha256:' + 'a' * 64)


class MirrorTests(unittest.TestCase):
    def test_any_target_collision_prevents_all_hub_writes(self):
        manifest = product()
        calls = []

        def registry(*args, **kwargs):
            calls.append(args)
            if args[:2] == ('manifest', 'get'):
                return b'{}'
            if args[:2] == ('manifest', 'head'):
                return b'sha256:' + b'f' * 64 if '/data-backend:' in args[2] else None
            self.fail('No mutation is allowed before completing preflight')

        with patch.object(mirror, 'load_release', return_value=(manifest, {})), patch.object(
            mirror, 'verify_aio', return_value=GHCR + '/all-in-one@sha256:' + '9' * 64,
        ), patch.object(mirror, '_index', return_value=[]), patch.object(mirror, 'regctl', side_effect=registry):
            with self.assertRaisesRegex(ValueError, 'Refusing to overwrite'):
                mirror.copy_release(Path('/unused'), 'aivision')
        self.assertFalse(any(call[0] == 'image' for call in calls))

    def test_all_six_copies_require_public_digest_readback(self):
        manifest = product()
        calls = []

        def registry(*args, **kwargs):
            calls.append(args)
            return None if args[:2] == ('manifest', 'head') else b'{}'

        with patch.object(mirror, 'load_release', return_value=(manifest, {})), patch.object(
            mirror, 'verify_aio', return_value=GHCR + '/all-in-one@sha256:' + '9' * 64,
        ), patch.object(mirror, '_index', return_value=[]), patch.object(mirror, 'regctl', side_effect=registry), patch.object(
            mirror, '_referrers', side_effect=lambda repository, subjects: dict.fromkeys(subjects, set()),
        ), patch.object(mirror, 'verify_public') as public:
            receipt = mirror.copy_release(Path('/unused'), 'aivision')
        copies = [call for call in calls if call[:2] == ('image', 'copy')]
        self.assertEqual(len(copies), 6)
        self.assertTrue(all('--force-recursive' in call and '--referrers' in call for call in copies))
        self.assertEqual(public.call_count, 6)
        self.assertEqual(receipt['smoke_status'], 'not-run')
        self.assertEqual(len(receipt['deployment_images']), 5)


if __name__ == '__main__':
    unittest.main()
