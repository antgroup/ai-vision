"""Offline checks for the Linux drill's artifact and evidence boundaries."""

import base64
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import docker_upgrade_drill as drill


class DockerUpgradeDrillTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def test_checks_frozen_attempt_and_binary_before_deployment(self):
        kit = self.root / 'kit'
        kit.mkdir()
        images = {name: 'ghcr.io/antgroup/ai-vision/' + role + '@sha256:' + 'b' * 64
                  for name, role in zip(drill.IMAGE_NAMES, drill.COMPONENTS[1:])}
        db = 'oceanbase/oceanbase-ce@sha256:' + 'c' * 64
        manifest = {'source_repository': 'antgroup/ai-vision', 'source_sha': 'a' * 40,
                    'product_version': '0.9.0', 'release_tag': 'v0.9.0', 'channel': 'stable',
                    'build_id': '42.2', 'workflow_url': 'https://github.com/antgroup/ai-vision/actions/runs/42/attempts/2',
                    'images': images, 'databases': {'oceanbase': db}}
        (kit / drill.MANIFEST).write_text(json.dumps(manifest))
        values = dict(zip(drill.IMAGE_VARS.values(), images.values()))
        values.update(OB_IMAGE=db, OB_BACKEND='oceanbase')
        values[drill.IDENTITY] = base64.b64encode(json.dumps(manifest).encode()).decode()
        (kit / drill.CE_VARS).write_text(''.join(f'{k}: {json.dumps(v)}\n' for k, v in values.items()))
        with tarfile.open(kit / drill.ARCHIVE, 'w:gz') as archive:
            entry = tarfile.TarInfo('aiv')
            entry.size = 7
            archive.addfile(entry, io.BytesIO(b'fixture'))
        (kit / 'SHA256SUMS').write_text(''.join(f'{drill.sha(p)}  {p.name}\n' for p in kit.iterdir()))
        receipt = self.root / 'receipt.json'
        frozen = {**manifest, 'status': 'qualified', 'assets': {
            p.name: {'sha256': drill.sha(p), 'size': p.stat().st_size} for p in kit.iterdir()}}
        receipt.write_text(json.dumps(frozen))
        binary = self.root / 'candidate'
        with self.assertRaisesRegex(ValueError, 'agreed release-images'):
            drill.prepare_kit(kit, binary, '42.1', receipt)
        self.assertFalse(binary.exists())
        checked, info = drill.prepare_kit(kit, binary, '42.2', receipt)
        self.assertEqual(checked, values)
        self.assertEqual(binary.read_bytes(), b'fixture')
        self.assertEqual(info['cli_sha256'], drill.sha(binary))
        frozen['assets'][drill.ARCHIVE]['sha256'] = '0' * 64
        receipt.write_text(json.dumps(frozen))
        with self.assertRaisesRegex(ValueError, 'frozen candidate bytes'):
            drill.prepare_kit(kit, self.root / 'other', '42.2', receipt)

    def test_dry_run_detects_a_modified_recovery_file(self):
        state, kit = self.root / 'state', self.root / 'kit'
        (state / 'upgrade').mkdir(parents=True)
        kit.mkdir()
        for name in ('vars.json', 'meta.json', 'datastore-backend'):
            (state / name).write_text('before')
        for name in (drill.MANIFEST, drill.ARCHIVE, drill.CE_VARS, 'SHA256SUMS'):
            (kit / name).write_text('asset')
        host = self.root / 'aiv'
        host.write_text('previous')
        recovery = state / 'upgrade' / 'original-vars.json'
        recovery.write_text('private')

        class UnexpectedMutation:
            def run(self, *args, **kwargs):
                recovery.write_text('changed')
                return SimpleNamespace(returncode=0, stdout='pending')

        with self.assertRaisesRegex(AssertionError, 'modified'):
            drill.check_read_only(UnexpectedMutation(), 'pending', [], state, host, kit, ['pending'], {})

    def test_evidence_drops_raw_output_and_private_values(self):
        values = drill.deployment_values('example', 'oceanbase', {})
        logs = self.root / 'private'
        logs.mkdir()
        smoke = drill.DrillSmoke(logs, self.root, values, self.root)
        output = ('raw credentials\nPermanent CLI: ' + values['SECRET_KEY'] + ' ' + str(self.root) + '\n')
        smoke.run('upgrade', [sys.executable, '-c', 'print(' + repr(output) + ')'])
        event = json.loads(smoke.events.read_text())
        self.assertEqual(event['exit_code'], 0)
        self.assertEqual(event['output'], ['Permanent CLI: [REDACTED] <private-runtime>'])

    def test_diagnosis_evidence_identifies_the_sql_canary(self):
        values = drill.deployment_values('example', 'oceanbase', {})
        smoke = drill.DrillSmoke(self.root / 'private', self.root, values, self.root)
        with patch.object(drill.Smoke, 'run', return_value=SimpleNamespace(returncode=0)) as run:
            drill.diagnosis_sql_canary(smoke, write=True)
            drill.diagnosis_sql_canary(smoke)
        for call, write in zip(run.call_args_list, (True, False), strict=True):
            self.assertIn('aiv_upgrade_probe', call.args[1][-1])
            self.assertEqual(json.loads(call.kwargs['stdin'])['write'], write)
        events = [json.loads(line)['step'] for line in smoke.events.read_text().splitlines()]
        self.assertEqual(events, ['diagnosis-database-sql-canary-write', 'diagnosis-database-sql-canary-read'])

    def test_account_check_uses_a_fresh_session_and_original_ingestion_credentials(self):
        original = Mock()
        original.name = 'fixture'
        original.smoke.values = {'SIGNOZ_USER_ROOT_PASSWORD': 'fixture-password'}
        with patch.object(drill, 'TraceCanary') as fresh:
            fresh.return_value.management.return_value = {'user': {'user_uuid': 'existing'}}
            result = drill.readback(original.smoke, original, 'existing')
            fresh.return_value.management.assert_any_call('/api/v1/auth/login', {
                'email': 'fixture@example.invalid', 'password': 'fixture-password'})
            self.assertTrue(result['original_account_login'])
            self.assertIs(fresh.return_value.ingest_token, original.ingest_token)
            self.assertIs(fresh.return_value.basic, original.basic)
            fresh.return_value.write_trace.assert_called_once()
            fresh.return_value.read.assert_called_once()
            original.read.assert_called_once()
