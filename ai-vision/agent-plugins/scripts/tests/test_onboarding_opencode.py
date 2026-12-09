from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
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
    def test_directory_selection_uses_effective_plugin_list(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            args = SimpleNamespace(config_dir=str(root))
            regular = root / 'opencode.json'
            overlay = root / 'opencode.jsonc'
            self.assertEqual(installer.opencode_config_path(root, args, v2=False), regular)

            overlay.write_text('{/* only JSONC */ "model": "default/model",}', encoding='utf-8')
            self.assertEqual(installer.opencode_config_path(root, args, v2=False), overlay)
            regular.write_text('{"plugin": ["existing"]}', encoding='utf-8')
            self.assertEqual(installer.opencode_config_path(root, args, v2=False), regular)
            self.assertEqual(installer.opencode_config_path(root, args, v2=True), overlay)
            overlay.write_text('{"plugin": [],}', encoding='utf-8')
            self.assertEqual(installer.opencode_config_path(root, args, v2=False), overlay)

            custom = root / 'other.jsonc'
            with patch.dict(os.environ, {'OPENCODE_CONFIG': str(custom), 'OPENCODE_CONFIG_DIR': str(root / 'ignored')}):
                self.assertEqual(installer.host_directory('opencode'), root)
                self.assertEqual(installer.opencode_config_path(root, SimpleNamespace(config_dir=None), v2=False), custom)
                self.assertEqual(installer.opencode_config_path(root, args, v2=False), overlay)

            global_root = root / 'opencode'
            global_root.mkdir()
            legacy = global_root / 'config.json'
            legacy.write_text('{"plugin":["legacy-plugin"]}', encoding='utf-8')
            (global_root / 'opencode.jsonc').touch()
            with patch.dict(os.environ, {'XDG_CONFIG_HOME': str(root)}):
                self.assertEqual(installer.opencode_config_path(global_root, args, v2=False), legacy)

    def test_jsonc_status_parser_preserves_literals_and_rejects_invalid_syntax(self):
        with tempfile.TemporaryDirectory() as temp:
            config_path = Path(temp) / 'opencode.json'
            config_path.write_text(
                '\ufeff{/* prefix */"model":"https://example.test//model/*,]", "plugin":["other", /* end */],}\n',
                encoding='utf-8',
            )
            self.assertEqual(installer.read_opencode_config(config_path), {
                'model': 'https://example.test//model/*,]', 'plugin': ['other'],
            })
            for text in ('{,}', '{"plugin":[,]}', '{"plugin":[1,,]}', '{"x":NaN}', '{"x":1} /*'):
                with self.subTest(text=text):
                    config_path.write_text(text, encoding='utf-8')
                    with self.assertRaisesRegex(installer.ConnectError, 'valid OpenCode JSON or JSONC'):
                        installer.read_opencode_config(config_path)

    @unittest.skipUnless(shutil.which('node'), 'Node.js is required for OpenCode registration')
    def test_jsonc_only_registration_verifies_both_host_generations(self):
        for version in ('1.18.34', '2.4.3'):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as temp:
                root = Path(temp).resolve() / 'work+team (test)'
                root.mkdir()
                config_path = root / 'opencode.jsonc'
                original = b'{\n  // OpenCode model settings\n  "model": "test/model",\n}'
                config_path.write_bytes(original)
                registrar = Path(__file__).resolve().parents[2] / 'opencode/scripts/register-opencode-plugin.mjs'
                shutil.copyfile(registrar, root / 'register-opencode.mjs')
                installed = root / 'observ-opencode'
                managed = root / 'managed'
                entry = installed / 'dist/index.js'
                entry.parent.mkdir(parents=True)
                entry.touch()
                (entry.parent / 'opencode-v2.js').touch()
                (installed / 'package.json').write_text(json.dumps({
                    'exports': {'./server': {'import': './dist/opencode-v2.js'}},
                }), encoding='utf-8')
                args = SimpleNamespace(config_dir=str(root), collection_mode='full')
                token = {'endpoint': 'https://vision.test/v1/traces', 'product': 'OpenCode'}
                plugin = {'key': 'opencode', 'host_version': version}

                with self.assertRaisesRegex(RuntimeError, 'confirmation failed'), config.ConfigTransaction() as tx:
                    installer.register_native(args, plugin, root, installed, managed, root, token, tx, config)
                    raise RuntimeError('confirmation failed')
                self.assertEqual(config_path.read_bytes(), original)
                self.assertFalse((root / 'observ-opencode.json').exists())

                with config.ConfigTransaction() as tx:
                    installer.register_native(args, plugin, root, installed, managed, root, token, tx, config)
                self.assertFalse((root / 'opencode.json').exists())
                self.assertIn(b'// OpenCode model settings', config_path.read_bytes())
                self.assertEqual(installer.read_opencode_config(config_path)['model'], 'test/model')
                self.assertTrue(installer.native_registered('opencode', root, installed, managed, args, plugin))

                sibling = root / 'opencode.json'
                sibling.write_text(
                    '{"plugin":["other-v1","observ-opencode@old"],'
                    '"plugins":[{"package":"other-v2"},{"package":"observ-opencode@old"}]}',
                    encoding='utf-8',
                )
                with config.ConfigTransaction() as tx:
                    installer.register_native(args, plugin, root, installed, managed, root, token, tx, config)
                self.assertEqual(installer.read_opencode_config(sibling), {
                    'plugin': ['other-v1'], 'plugins': [{'package': 'other-v2'}],
                })
                self.assertTrue(installer.native_registered('opencode', root, installed, managed, args, plugin))

    @unittest.skipUnless(shutil.which('node'), 'Node.js is required for OpenCode registration')
    def test_custom_symlink_preserves_settings_location_and_cleans_active_siblings(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp).resolve()
            root = directory / 'opencode'
            root.mkdir()
            target = directory / 'target.jsonc'
            target.write_text('{"plugin":["custom-plugin"],}', encoding='utf-8')
            custom = root / 'custom.jsonc'
            try:
                custom.symlink_to(target)
            except OSError as error:
                self.skipTest(f'File symlinks are unavailable: {error}')

            legacy = root / 'config.json'
            legacy.write_text('{"plugin":["legacy-plugin","observ-opencode@old"]}', encoding='utf-8')
            overlay = root / 'opencode.jsonc'
            overlay.touch()
            shared = directory / 'shared.json'
            shared.write_bytes(b'{"plugin":["observ-opencode@shared"]}')
            (root / 'opencode.json').symlink_to(shared)
            registrar = Path(__file__).resolve().parents[2] / 'opencode/scripts/register-opencode-plugin.mjs'
            shutil.copyfile(registrar, root / 'register-opencode.mjs')
            installed = root / 'observ-opencode'
            entry = installed / 'dist/index.js'
            entry.parent.mkdir(parents=True)
            entry.touch()
            managed = root / 'managed'
            args = SimpleNamespace(config_dir=None, collection_mode='full')
            token = {'endpoint': 'https://vision.test/v1/traces', 'product': 'OpenCode'}
            plugin = {'key': 'opencode', 'host_version': '1.18.34'}

            with patch.dict(os.environ, {'OPENCODE_CONFIG': str(custom), 'XDG_CONFIG_HOME': str(directory)}):
                self.assertEqual(installer.host_directory('opencode'), root)
                with config.ConfigTransaction() as tx:
                    installer.register_native(args, plugin, root, installed, managed, root, token, tx, config)
                self.assertTrue(installer.native_registered('opencode', root, installed, managed, args, plugin))

            self.assertTrue(custom.is_symlink())
            self.assertTrue((root / 'observ-opencode.json').is_file())
            self.assertFalse((directory / 'observ-opencode.json').exists())
            self.assertEqual(installer.read_opencode_config(target)['plugin'], ['custom-plugin', entry.as_uri()])
            self.assertEqual(installer.read_opencode_config(legacy)['plugin'], ['legacy-plugin'])
            self.assertEqual(overlay.read_bytes(), b'')
            self.assertEqual(shared.read_bytes(), b'{"plugin":["observ-opencode@shared"]}')

    @unittest.skipUnless(shutil.which('node'), 'Node.js is required for OpenCode registration')
    def test_custom_jsonc_install_receipt_and_invalid_config(self):
        agent_uuid = '12345678-1234-1234-1234-123456789abc'
        base = 'https://vision.test'
        for valid in (False, True):
            with self.subTest(valid=valid), tempfile.TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                custom = root / 'custom.jsonc'
                original = b'{"plugin": [/* existing plugins */ "other",],}' if valid else b'{"plugin": [/* invalid */ ,]}'
                custom.write_bytes(original)
                package = root / 'fixture.tgz'
                with tarfile.open(package, 'w:gz') as bundle:
                    for name, data in {'package/package.json': b'{"name":"observ-opencode"}',
                                       'package/dist/index.js': b'// test collector'}.items():
                        member = tarfile.TarInfo(name)
                        member.size = len(data)
                        bundle.addfile(member, io.BytesIO(data))
                scripts = Path(__file__).resolve().parents[1]
                registrar = scripts.parent / 'opencode/scripts/register-opencode-plugin.mjs'
                support_files = {'register-opencode.mjs': registrar, 'native_config.py': scripts / 'native_config.py'}

                def download_support(_catalog, name, _base, destination):
                    shutil.copyfile(support_files[name], destination / name)

                args = SimpleNamespace(agent='opencode', agent_uuid=agent_uuid, base_url=base,
                                       config_dir=None, dry_run=False, collection_mode='full',
                                       collection_mode_source='argument', space_id='space')
                plugin = {'key': 'opencode', 'name': 'OpenCode', 'product': 'OpenCode',
                          'host_version': '1.18.34', 'package': 'observ-opencode'}
                token = {'agent_uuid': agent_uuid, 'space_id': 'space', 'agent_product': 'OpenCode',
                         'endpoint': base + '/v1/traces', 'expires_in': 900}
                item = {'sha256': '1' * 64, 'platform': 'all', 'arch': 'all'}
                with (patch.dict(os.environ, {'OPENCODE_CONFIG': str(custom)}),
                      patch.object(installer, 'preflight', return_value=(
                          'opencode', base, {}, {'version': 'test'}, plugin, root, item)),
                      patch.object(installer, 'install_authorization', return_value=(token, {'space_key': 'test-placeholder'})),
                      patch.object(installer, 'download', return_value=package),
                      patch.object(installer, 'download_support', side_effect=download_support),
                      patch.object(installer, 'request_data', return_value={
                          **token, 'status': 1}) as request,
                      redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())):
                    if not valid:
                        with self.assertRaises(installer.ConnectError):
                            installer.install(args)
                        request.assert_not_called()
                        self.assertEqual(custom.read_bytes(), original)
                    else:
                        installer.install(args)
                        self.assertTrue(request.call_args.args[0].endswith('/installation-complete'))
                        managed = root / 'aivision/opencode'
                        receipt = json.loads((managed / 'installation.json').read_text(encoding='utf-8'))
                        self.assertEqual(receipt['opencode_config_file'], str(custom))
                        # The CLI uses the saved directory for status, even in a new shell.
                        status_args = SimpleNamespace(**{**vars(args), 'config_dir': str(root)})
                        with patch.object(installer.shutil, 'which', return_value=None):
                            self.assertEqual(installer.installation_status(status_args)['registration'], 'verified')
                        self.assertEqual(installer.read_opencode_config(custom)['plugin'][0], 'other')
                    self.assertFalse((root / 'opencode.json').exists())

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
