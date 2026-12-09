from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_onboarding import config, installer


class OpenCodeOnboardingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        entry = {'key': 'opencode', 'version': '0.3.4',
                 'plugin': {'key': 'opencode', 'host': 'opencode', 'name': 'OpenCode', 'product': 'OpenCode'},
                 'downloads': [{'platform': 'all', 'arch': 'all'}]}
        self.request = self.enterContext(patch.object(installer, 'request_data', return_value={'agents': [entry]}))
        self.enterContext(patch.object(installer.shutil, 'which', side_effect={'opencode': '/fake/opencode', 'node': '/fake/node'}.get))
        self.run_host = self.enterContext(patch.object(installer.subprocess, 'run'))

    def invoke(self, agent, *flags):
        argv = ['connect', '--agent', agent, '--base-url', 'https://vision.test',
                '--config-dir', str(self.root), *flags]
        with patch.object(sys, 'argv', argv), redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            result = installer.main()
        return result, stdout.getvalue(), stderr.getvalue()

    def test_incompatible_host_fails_before_credentials_or_config_changes(self):
        config = self.root / 'opencode.json'
        config.write_text('{}', encoding='utf-8')
        for agent, flags in [('opencode', ['--dry-run', '--format', 'json']),
                             ('ocd', ['--agent-uuid', '12345678-1234-1234-1234-123456789abc', '--installation-token', 'aiv-install-test'])]:
            with self.subTest(flags=flags):
                self.request.reset_mock()
                self.run_host.return_value = SimpleNamespace(returncode=0, stdout='opencode v2.4.2\n', stderr='')
                result, stdout, stderr = self.invoke(agent, *flags)
                self.assertEqual(result, 2)
                self.assertEqual(stdout, '')
                self.assertIn('OpenCode 2.4.2 is not supported', stderr)
                self.assertIn('2.4.3 or later', stderr)
                self.request.assert_called_once_with('https://vision.test/api/public/onboarding/catalog.json')
                self.assertEqual(list(self.root.iterdir()), [config])
                self.assertEqual(config.read_text(encoding='utf-8'), '{}')

    def test_supported_opencode_versions_are_ready(self):
        for version in ('1.18.34', 'OpenCode v1.18.34', 'opencode v2.4.3'):
            with self.subTest(version=version):
                self.run_host.return_value = SimpleNamespace(returncode=0, stdout=version + '\n', stderr='')
                result, stdout, stderr = self.invoke('opencode', '--dry-run', '--format', 'json')
                self.assertEqual((result, stderr), (0, ''))
                self.assertIs(json.loads(stdout)['ready'], True)
                self.assertEqual(list(self.root.iterdir()), [])

    def test_unverified_host_cannot_pass_preflight(self):
        for status, version in [(0, 'unrecognized'), (0, ''), (1, '1.18.34')]:
            with self.subTest(status=status, version=version):
                self.run_host.return_value = SimpleNamespace(returncode=status, stdout=version, stderr='')
                result, stdout, stderr = self.invoke('opencode', '--dry-run')
                self.assertEqual((result, stdout), (2, ''))
                self.assertIn('opencode --version', stderr)
        self.run_host.side_effect = subprocess.TimeoutExpired('opencode', 10)
        result, stdout, stderr = self.invoke('opencode', '--dry-run')
        self.assertEqual((result, stdout), (2, ''))
        self.assertIn('opencode --version', stderr)


class OpenCodeRegistrationTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node.js is required for OpenCode registration')
    def test_registers_plugin_through_symlinked_support_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            support = root / 'support'
            support.mkdir()
            alias = root / 'linked-support'
            try:
                alias.symlink_to(support, target_is_directory=True)
            except OSError as error:
                self.skipTest(f'Directory symlinks are unavailable: {error}')
            registrar = Path(__file__).resolve().parents[2] / 'opencode/scripts/register-opencode-plugin.mjs'
            shutil.copyfile(registrar, support / 'register-opencode.mjs')
            installed = root / 'observ-opencode'
            entry = installed / 'dist/index.js'
            entry.parent.mkdir(parents=True)
            entry.touch()
            args = SimpleNamespace(config_dir=str(root), collection_mode='full')
            token = {'endpoint': 'https://vision.test/v1/traces', 'product': 'OpenCode'}
            with config.ConfigTransaction() as transaction:
                installer.register_native(args, {'key': 'opencode'}, root, installed, root / 'managed',
                                          alias, token, transaction, config)
            self.assertEqual(json.loads((root / 'opencode.json').read_text(encoding='utf-8'))['plugin'], [entry.as_uri()])

    @unittest.skipUnless(shutil.which('node'), 'Node.js is required for OpenCode registration')
    def test_v2_registration_uses_the_package_directory_and_can_switch_back(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            config_path = root / 'opencode.json'
            config_path.write_text(json.dumps({'plugin': ['observ-opencode', 'opencode-replay', 'other-plugin']}), encoding='utf-8')
            registrar = Path(__file__).resolve().parents[2] / 'opencode/scripts/register-opencode-plugin.mjs'
            shutil.copyfile(registrar, root / 'register-opencode.mjs')
            installed = root / 'observ-opencode'
            managed = root / 'managed'
            entry = installed / 'dist/index.js'
            entry.parent.mkdir(parents=True)
            entry.touch()
            args = SimpleNamespace(config_dir=str(root), collection_mode='privacy')
            token = {'endpoint': 'https://vision.test/v1/traces', 'product': 'OpenCode'}
            plugin = {'key': 'opencode', 'host_version': 'opencode v2.4.3'}
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop('OPENCODE_CONFIG', None)
                with self.assertRaisesRegex(installer.ConnectError, 'no OpenCode 2.x entry point'), config.ConfigTransaction() as tx:
                    installer.register_native(args, plugin, root, installed, managed, root, token, tx, config)
                (entry.parent / 'opencode-v2.js').touch()
                (installed / 'package.json').write_text(json.dumps({'exports': {'./server': {'import': './dist/opencode-v2.js'}}}), encoding='utf-8')
                for _ in range(2):
                    with config.ConfigTransaction() as tx:
                        installer.register_native(args, plugin, root, installed, managed, root, token, tx, config)
                self.assertEqual(json.loads(config_path.read_text(encoding='utf-8')), {
                    'plugin': ['opencode-replay', 'other-plugin'],
                    'plugins': [{'package': installed.as_uri(), 'options': {'standaloneConfigPath': str(root / 'observ-opencode.json')}}],
                })
                self.assertTrue(installer.native_registered('opencode', root, installed, managed, args, plugin))
                plugin['host_version'] = '1.18.34'
                self.assertFalse(installer.native_registered('opencode', root, installed, managed, args, plugin))
                with config.ConfigTransaction() as tx:
                    installer.register_native(args, plugin, root, installed, managed, root, token, tx, config)
                self.assertEqual(json.loads(config_path.read_text(encoding='utf-8')),
                                 {'plugin': ['opencode-replay', 'other-plugin', entry.as_uri()]})
                self.assertTrue(installer.native_registered('opencode', root, installed, managed, args, plugin))
