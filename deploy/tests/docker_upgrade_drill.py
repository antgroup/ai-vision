"""Rehearse a v0.7.1 managed Docker OceanBase CE upgrade on an isolated Linux amd64 host.

Use the complete public baseline and a single agreed release-images run/attempt.
Only typed evidence leaves the private runtime. All resources belong to this drill.
"""

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import tarfile
import tempfile
import uuid

from release_upgrade_smoke import diagnosis_record as diagnosis_sql_canary
from seekdb_deploy_smoke import (
    CANDIDATE_PLATFORM, COMPONENTS, CONTAINER_VARS, IMAGE_VARS, Smoke, TraceCanary,
    database_config, deployment_values, handle_termination, private_vars,
)


ARCHIVE = 'aiv-linux-x64.tar.gz'
MANIFEST = 'release-manifest.json'
CE_VARS = 'release-images.vars.yaml'
IDENTITY = 'AIVISION_RELEASE_MANIFEST_BASE64'
IMAGE_NAMES = ('signoz-ob', 'antcollector-gw', 'aivision-be', 'agentlens', 'aivision-fe')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare_kit(directory, destination, build_id=None, acceptance=None):
    """Check the three selected assets before extracting a single regular CLI."""
    checksums = {}
    for line in (directory / 'SHA256SUMS').read_text().splitlines():
        digest, name = line.split()
        if name in checksums or not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError('invalid or ambiguous SHA256SUMS')
        checksums[name] = digest
    hashes = {name: sha(directory / name) for name in (ARCHIVE, MANIFEST, CE_VARS)}
    if any(checksums.get(name) != digest for name, digest in hashes.items()):
        raise ValueError('release asset SHA-256 mismatch')

    manifest = json.loads((directory / MANIFEST).read_bytes())
    version = manifest['product_version']
    if (manifest['source_repository'] != 'antgroup/ai-vision' or manifest['release_tag'] != 'v' + version
            or not re.fullmatch(r'[0-9a-f]{40}', manifest['source_sha'])):
        raise ValueError('unexpected release identity')
    if build_id is None:
        if version != '0.7.1' or manifest['channel'] != 'stable' or manifest['build_id'] != '48422640920.2':
            raise ValueError('expected the published stable v0.7.1 baseline')
    else:
        run, attempt = build_id.split('.')
        url = f'https://github.com/antgroup/ai-vision/actions/runs/{run}/attempts/{attempt}'
        if manifest['build_id'] != build_id or manifest['workflow_url'] != url:
            raise ValueError('target kit differs from the agreed release-images run and attempt')
        if acceptance:
            receipt = json.loads(acceptance.read_bytes())
            if (receipt.get('status') != 'qualified' or any(receipt.get(key) != manifest[key] for key in
                    ('source_repository', 'source_sha', 'product_version', 'release_tag', 'build_id'))):
                raise ValueError('candidate receipt differs from the agreed build')
            for name in (*hashes, 'SHA256SUMS'):
                path = directory / name
                if receipt['assets'][name] != {'size': path.stat().st_size, 'sha256': sha(path)}:
                    raise ValueError('selected kit differs from frozen candidate bytes')
        if (manifest['channel'] not in ('daily', 'rc', 'stable')
                or tuple(map(int, version.split('-')[0].split('.'))) < (0, 9, 0)):
            raise ValueError('expected an upgrade-capable target from the 0.9 release cycle or later')

    values = {}
    for line in (directory / CE_VARS).read_text().splitlines():
        if line.strip() and not line.lstrip().startswith('#'):
            key, _, scalar = line.partition(':')
            if key in values:
                raise ValueError('duplicate release variable')
            values[key] = json.loads(scalar)
    if (set(values) != {*IMAGE_VARS.values(), IDENTITY, 'OB_BACKEND', 'OB_IMAGE'}
            or values['OB_BACKEND'] != 'oceanbase' or values['OB_IMAGE'] != manifest['databases']['oceanbase']
            or json.loads(base64.b64decode(values[IDENTITY], validate=True)) != manifest):
        raise ValueError('CE variables differ from the manifest')
    for key, name, role in zip(IMAGE_VARS.values(), IMAGE_NAMES, COMPONENTS[1:]):
        if (values[key] != manifest['images'][name] or not re.fullmatch(
                rf'ghcr\.io/antgroup/ai-vision/{role}@sha256:[0-9a-f]{{64}}', values[key])):
            raise ValueError('unexpected service digest')
    if not re.fullmatch(r'oceanbase/oceanbase-ce@sha256:[0-9a-f]{64}', values['OB_IMAGE']):
        raise ValueError('unexpected CE digest')
    with tarfile.open(directory / ARCHIVE, 'r:gz') as archive:
        members = [member for member in archive if member.name == 'aiv']
        if len(members) != 1 or not members[0].isfile() or not 0 < members[0].size <= 128 << 20:
            raise ValueError('expected one regular CLI')
        with archive.extractfile(members[0]) as source, destination.open('xb') as output:
            shutil.copyfileobj(source, output)
    destination.chmod(0o700)
    info = {key: manifest[key] for key in ('product_version', 'channel', 'source_sha', 'build_id', 'workflow_url')}
    info.update(assets=hashes, cli_sha256=sha(destination))
    return values, info


class DrillSmoke(Smoke):
    """Keep raw stdout private and export a timestamped allowlist of command outcomes."""

    def __init__(self, logs, runtime, values, evidence):
        super().__init__(logs, runtime, values)
        self.events = evidence / 'events.jsonl'

    def run(self, label, command, **options):
        # The shared probe writes a row to aiv_upgrade_probe in the AgentLens
        # database. Use that scope for the exported event and private log.
        if label in ('diagnosis-record-write', 'diagnosis-record-read'):
            label = label.replace('diagnosis-record-', 'diagnosis-database-sql-canary-')
        event = {'at': datetime.now(timezone.utc).isoformat(), 'step': label}
        try:
            result = super().run(label, command, **options)
            event['exit_code'] = result.returncode
            if label in ('plan', 'old-kit', 'missing-images', 'upgrade', 'pending-plan', 'retry'):
                prefixes = ('Docker / OceanBase CE:', 'Preserve database ', 'Dry run complete.',
                            'Resuming verified upgrade stage:', 'Services and persisted state verified.',
                            'Applying verified local images', 'Verified database healthy ', 'Services:',
                            'Verification:', 'Permanent CLI:', 'aiv: target v0.7.1 predates aiv upgrade')
                event['output'] = [self.sanitize(line).replace(str(self.runtime), '<private-runtime>')
                                   for line in result.stdout.splitlines() if line.startswith(prefixes)]
            return result
        finally:
            event['finished_at'] = datetime.now(timezone.utc).isoformat()
            with self.events.open('a') as stream:
                stream.write(json.dumps(event) + '\n')


def service_versions(smoke, phase):
    manifest = json.loads(base64.b64decode(smoke.values[IDENTITY]))
    refs = [smoke.values[key] for key in IMAGE_VARS.values()]
    rows = smoke.run(phase + '-labels', ['docker', 'image', 'inspect', '--format',
                                         '{{json .Config.Labels}}', *refs]).stdout.splitlines()
    if len(rows) != len(refs):
        raise AssertionError('incomplete service build inventory')
    versions = {}
    for role, name, raw in zip(COMPONENTS[1:], IMAGE_NAMES, rows):
        labels = json.loads(raw) or {}
        if role == 'data-backend':
            mirror = manifest['data_backend_mirror']
            if mirror['mirror_ref'] != manifest['images'][name] or (
                    mirror['upstream_ref'].split('@')[-1] != mirror['mirror_ref'].split('@')[-1]):
                raise AssertionError('SigNoz mirror digest mismatch')
            versions[role] = {'upstream': mirror['upstream_ref']}
            continue
        actual = {'product_version': labels.get('org.opencontainers.image.version'),
                  'source_sha': labels.get('org.opencontainers.image.revision'),
                  'build_id': labels.get('io.aivision.build-id')}
        if any(value != manifest['component_builds'][name][key] for key, value in actual.items()):
            raise AssertionError('component build mismatch for ' + role)
        versions[role] = actual
    return versions


def inventory(smoke, label):
    names = [smoke.values[key] for key in CONTAINER_VARS]
    template = '{{.Id}} {{.State.StartedAt}} {{json .NetworkSettings.Ports}}'
    lines = smoke.run(label, ['docker', 'inspect', '--format', template, *names]).stdout.splitlines()
    if len(lines) != len(names):
        raise AssertionError('incomplete Docker inventory')
    result = {}
    for role, name, line in zip(COMPONENTS, names, lines):
        identity, started, ports = line.split(' ', 2)
        if not re.fullmatch(r'[0-9a-f]{64}', identity) or started.startswith('0001-'):
            raise AssertionError('missing running container identity')
        result[role] = {'name': name, 'id': identity, 'started_at': started, 'ports': json.loads(ports)}
    return result


def control_snapshot(state, host, kit):
    # Exclude the live metastore and application logs. Their writers remain up.
    files = [state / name for name in ('vars.json', 'meta.json', 'datastore-backend')]
    files.extend(path for path in (state / 'upgrade').rglob('*') if path.is_file())
    files.extend(kit / name for name in ('SHA256SUMS', MANIFEST, CE_VARS, ARCHIVE))
    files.append(host)
    return {path: (path.lstat().st_mode, path.lstat().st_mtime_ns, sha(path)) for path in files}


def check_read_only(smoke, label, command, state, host, kit, expected, before, success=True):
    original = control_snapshot(state, host, kit)
    result = smoke.run(label, [*command, '--dry-run'], check=False)
    if (result.returncode == 0) != success or not all(text in result.stdout for text in expected):
        raise AssertionError(f'{label} did not report the expected plan or refusal')
    if control_snapshot(state, host, kit) != original or inventory(smoke, label + '-after') != before:
        raise AssertionError(f'{label} modified the deployment, CLI or kit')
    return {'exit_code': result.returncode, 'expected_output': expected, 'state_and_containers_unchanged': True}


def readback(smoke, trace, user):
    # A separate cookie jar proves sign-in again with the original account.
    fresh = TraceCanary(smoke, trace.name + '-after')
    fresh.management('/api/v1/auth/csrf')
    login = fresh.management('/api/v1/auth/login', {
        'email': trace.name + '@example.invalid', 'password': smoke.values['SIGNOZ_USER_ROOT_PASSWORD']})
    if not user or login['user']['user_uuid'] != user or fresh.management('/api/v1/auth/me')['user']['user_uuid'] != user:
        raise AssertionError('original account could not sign in after upgrade')
    retained = trace.read()
    fresh.ingest_token, fresh.basic = trace.ingest_token, trace.basic
    fresh.write_trace()
    new = fresh.read()
    return {'original_account_login': True, 'original_agent_and_space_key': True,
            'old_trace': retained, 'new_trace': new}


def run(args, runtime, summary):
    old, target = runtime / 'baseline', runtime / 'target'
    source, summary['source'] = prepare_kit(args.baseline_dir, old)
    release, summary['target'] = prepare_kit(args.target_dir, target, args.build_id, args.acceptance)
    if args.acceptance:
        summary['target']['candidate_receipt_sha256'] = sha(args.acceptance)
    if all(source[key] == release[key] for key in IMAGE_VARS.values()):
        raise ValueError('same-image recast cannot qualify a release upgrade')
    if platform.system() != 'Linux' or platform.machine() != 'x86_64':
        raise ValueError('run the drill on an isolated native Linux amd64 host')

    ns = 'aiv-upgrade-' + uuid.uuid4().hex[:12]
    database, volumes = database_config('oceanbase', ns)
    values = deployment_values(ns, 'oceanbase', database)
    values.update(source, IMAGE_PULL='always')
    settings = runtime / 'private.yaml'
    private_vars(settings, values)
    work = runtime / 'work'
    state = work / ns / 'state'
    record = state / 'upgrade' / 'upgrade-state.json'
    host = runtime / 'bin' / 'aiv'
    host.parent.mkdir()
    host.symlink_to(old)
    logs = runtime / 'private-logs'
    logs.mkdir()
    smoke = DrillSmoke(logs, runtime, values, args.out)
    smoke.env.update(PATH=str(host.parent) + os.pathsep + smoke.env['PATH'], DOCKER_DEFAULT_PLATFORM=CANDIDATE_PLATFORM)
    smoke.env.pop('DOCKER_BIN', None)
    summary.update(namespace=ns, driver='docker', datastore='oceanbase', kernel=platform.release(),
                   machine=platform.machine(), workdir='<private-runtime>/work')
    for binary, key in ((old, 'source'), (target, 'target')):
        observed = smoke.run(key + '-cli-version', [binary, '--version']).stdout.strip()
        if observed != 'aiv ' + summary[key]['product_version']:
            raise ValueError(f'{key} CLI version differs from the manifest')
    capabilities = json.loads(smoke.run('capabilities', [target, 'upgrade', '--capabilities']).stdout)
    if capabilities.get('upgrade_apply') is not True or capabilities.get('protocol') != 1:
        raise ValueError('target lacks the required upgrade protocol')
    summary['docker'] = smoke.run('docker-version', ['docker', 'version', '--format',
                                  '{{.Server.Os}}/{{.Server.Arch}} {{.Server.Version}}']).stdout.strip()
    if summary['docker'].split()[0] != CANDIDATE_PLATFORM:
        raise ValueError('expected native linux/amd64 Docker')

    names = [values[key] for key in CONTAINER_VARS]
    network = values['DOCKER_NETWORK']
    for kind, resources in [('container', names), ('volume', volumes), ('network', [network])]:
        for name in resources:
            result = smoke.run('check-absent-' + name, ['docker', kind, 'inspect', '--format', '{{.Name}}', name], check=False)
            if result.returncode == 0 or not re.search(r'no such|not found', result.stdout, re.I):
                raise RuntimeError('cannot establish absence of ' + kind + ' ' + name)
    selectors = ['--namespace', ns, '--workdir', str(work)]
    command = [target, 'upgrade', '--from-dir', args.target_dir, *selectors]
    try:
        smoke.run('create-network', ['docker', 'network', 'create', '--label', 'aivision.deploy-smoke=' + ns, network])
        for path in ('logs/be-runtime', 'logs/agentlens', 'state/signoz-metastore'):
            (work / ns / path).mkdir(parents=True, exist_ok=True)
        smoke.run('cast-baseline', [old, 'cast', *selectors, '--vars-file', settings], timeout=1800)
        summary['before'] = inventory(smoke, 'before')
        summary['source_health'] = smoke.healthy([old, 'status', *selectors], 'source-health')
        summary['source_images'] = smoke.images('source-images', require_pinned=True)
        summary['source_builds'] = service_versions(smoke, 'source')
        saved = json.loads((state / 'vars.json').read_bytes())
        identity = smoke.database_identity('source')
        summary['database_mounts'] = identity['database_mounts']
        trace = TraceCanary(smoke, ns)
        summary['source_version'] = trace.version()
        trace.ingest()
        user = trace.management('/api/v1/auth/me')['user']['user_uuid']
        summary['original_trace'] = trace.read()
        diagnosis_sql_canary(smoke, write=True)
        old_kit = [target, 'upgrade', '--from-dir', args.baseline_dir, *selectors]
        summary['old_kit'] = check_read_only(smoke, 'old-kit', old_kit, state, host, args.baseline_dir,
                                             ['predates aiv upgrade'], summary['before'], False)
        missing = []
        for key in IMAGE_VARS.values():
            result = smoke.run('inspect-' + key, ['docker', 'image', 'inspect', release[key]], check=False)
            if result.returncode:
                missing.append(key)
        if missing:
            summary['missing_images'] = check_read_only(smoke, 'missing-images', command, state, host,
                                                        args.target_dir, ['image unavailable'], summary['before'], False)
            for key in missing:
                smoke.run('cache-' + key, ['docker', 'pull', '--platform', CANDIDATE_PLATFORM, release[key]], timeout=1200)
        else:
            summary['missing_images'] = 'unexercised: all target images were already cached'
        summary['dry_run'] = check_read_only(smoke, 'plan', command, state, host, args.target_dir,
                                             [ns, 'current=v0.7.1', 'target=v' + summary['target']['product_version']],
                                             summary['before'])

        # The only failure during the actual upgrade is a symlink at the
        # permanent CLI entry. This works as root as well as unprivileged users.
        result = smoke.run('upgrade', [*command, '--yes'], timeout=1800, check=False)
        if (result.returncode == 0 or 'Only CLI replacement remains' not in result.stdout
                or json.loads(record.read_bytes())['stage'] != 'cli_replace'
                or not host.is_symlink() or sha(host) != summary['source']['cli_sha256']):
            raise AssertionError('expected exactly one pending host CLI replacement')
        summary['cli_failure'] = {'cause': 'symlink', 'stage': 'cli_replace', 'exit_code': result.returncode}
        summary['upgraded'] = inventory(smoke, 'upgraded')
        for role in COMPONENTS:
            if summary['upgraded'][role]['ports'] != summary['before'][role]['ports']:
                raise AssertionError('published ports changed for ' + role)
        for key in (*IMAGE_VARS.values(), IDENTITY):
            saved[key] = values[key] = release[key]
        if json.loads((state / 'vars.json').read_bytes()) != saved:
            raise AssertionError('persisted target pins or private settings differ')
        summary['target_images'] = smoke.images('target-images', require_pinned=True)
        if (summary['target_images']['platforms']['database'] != summary['source_images']['platforms']['database']
                or smoke.database_identity('target') != identity):
            raise AssertionError('database image, volumes or organization changed')
        summary['target_builds'] = service_versions(smoke, 'target')
        summary['target_version'] = trace.version()
        summary['target_health'] = smoke.healthy([target, 'status', *selectors], 'target-health')
        summary['retention'] = readback(smoke, trace, user)
        if summary['retention']['old_trace'] != summary['original_trace']:
            raise AssertionError('historical trace mismatch')
        summary['preserved'] = ['private settings', 'ports', 'database image and volumes', 'organization']
        diagnosis_sql_canary(smoke)
        summary['preserved'].append('diagnosis database SQL canary')
        summary['pending_dry_run'] = check_read_only(smoke, 'pending-plan', command, state, host, args.target_dir,
                                                     ['replacement pending'], summary['upgraded'])
        host.unlink()
        shutil.copy2(old, host)
        retry = smoke.run('retry', [*command, '--yes'], timeout=300)
        summary['after_retry'] = inventory(smoke, 'retry-times')
        if (summary['after_retry'] != summary['upgraded'] or sha(host) != summary['target']['cli_sha256']
                or json.loads(record.read_bytes())['stage'] != 'completed'):
            raise AssertionError('retry restarted a container or did not install the verified CLI')
        summary['retry_health'] = smoke.healthy(['aiv', 'status', *selectors], 'retry-health')
        installed = smoke.run('installed', ['aiv', '--version']).stdout.strip()
        if installed != 'aiv ' + summary['target']['product_version']:
            raise AssertionError('PATH does not resolve the installed CLI')
        summary['retry'] = {'exit_code': retry.returncode, 'installed': installed,
                            'archive_binary_matched': True, 'service_start_times_unchanged': True}
    finally:
        # Even a failed first cast may need the exact generated resource names.
        smoke.env.update({'AIV_VAR_' + key: value for key, value in values.items()})
        errors = smoke.cleanup([old, 'destroy', *selectors, '--purge', '-y'], names, volumes, [network])
        summary['cleanup'] = 'failed' if errors else 'passed'
        if errors:
            raise RuntimeError('drill-owned resources require cleanup')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-dir', required=True, type=Path)
    parser.add_argument('--target-dir', required=True, type=Path)
    parser.add_argument('--build-id', required=True, help='agreed release-images RUN_ID.ATTEMPT')
    parser.add_argument('--acceptance', type=Path, help='check selected bytes against candidate-acceptance.json')
    parser.add_argument('--out', required=True, type=Path, help='new directory for redacted evidence')
    parser.add_argument('--runtime-base', type=Path, help='private work area shared with the Docker daemon')
    args = parser.parse_args()
    if not re.fullmatch(r'[1-9][0-9]*\.[1-9][0-9]*', args.build_id):
        parser.error('use a numeric release-images RUN_ID.ATTEMPT')
    args.baseline_dir, args.target_dir = args.baseline_dir.resolve(), args.target_dir.resolve()
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    handle_termination()
    summary = {'status': 'failed', 'started_at': datetime.now(timezone.utc).isoformat()}
    try:
        with tempfile.TemporaryDirectory(prefix='aiv-ce-drill-', dir=args.runtime_base) as folder:
            run(args, Path(folder).resolve(), summary)
        summary['status'] = 'passed'
    except Exception as error:
        # Raw command output, credentials and API responses stay private.
        summary['error'] = type(error).__name__
        if type(error) in (AssertionError, RuntimeError, ValueError):
            summary['error'] += ': ' + str(error)
    finally:
        summary['finished_at'] = datetime.now(timezone.utc).isoformat()
        evidence = json.dumps(summary, indent=2)
        (args.out / 'summary.json').write_text(evidence + '\n')
        print(evidence)
    return 0 if summary['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
