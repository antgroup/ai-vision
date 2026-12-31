#!/usr/bin/env python3
"""Exercise `aiv upgrade` on a real Docker deployment with managed OceanBase CE.

Run it on a disposable native Linux amd64 host with Docker, passwordless sudo
(for `chattr`) and an ext4 temporary directory. It needs about 5 GB of free
memory and 40 GB of disk. Download SHA256SUMS, release-manifest.json,
release-images.vars.yaml and aiv-linux-x64.tar.gz of both releases first:

  python3 deploy/tests/docker_upgrade_smoke.py --baseline-dir v0.7.1 \\
    --target-dir v0.9.0 --out evidence

The baseline CLI creates the deployment. The target must then reject unusable
bundles, missing images and changed settings before it stops anything, upgrade
the five services, fail only when it replaces the permanent CLI, and finish on a
retry without a restart. --interrupt also kills the upgrade while it replaces
services and makes it fail while it saves the settings.

--target-cli PATH tests a CLI that no release contains yet. It copies
--target-dir, replaces only the CLI archive and regenerates SHA256SUMS. The
images and the manifest stay the published ones, so this does not qualify a
release; summary.json records the difference.

Credentials and raw state stay in a private temporary directory. Files in --out
are redacted and scanned for every generated credential.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

from release_upgrade_smoke import diagnosis_record
from seekdb_deploy_smoke import (
    CANDIDATE_PLATFORM, COMPONENTS, CONTAINER_VARS, IMAGE_VARS, Smoke, TraceCanary, database_config,
    deployment_values, handle_termination, private_vars,
)

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = 'aiv-linux-x64.tar.gz'
IDENTITY = 'AIVISION_RELEASE_MANIFEST_BASE64'
BUNDLE = ('SHA256SUMS', 'release-manifest.json', 'release-images.vars.yaml', ARCHIVE)
# Names in the release manifest, in the order of COMPONENTS.
PRODUCTS = dict(zip(COMPONENTS[1:], ('signoz-ob', 'antcollector-gw', 'aivision-be', 'agentlens', 'aivision-fe')))


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def open_bundle(directory, cli):
    """Verify a bundle independently of aiv and extract its CLI."""
    sums = dict(reversed(line.split()) for line in (directory / 'SHA256SUMS').read_text().splitlines())
    for name in BUNDLE[1:]:
        if sums.get(name) != sha256(directory / name):
            raise ValueError(f'{directory.name}: SHA-256 mismatch for {name}')
    with tarfile.open(directory / ARCHIVE) as archive, archive.extractfile('aiv') as source, cli.open('xb') as output:
        shutil.copyfileobj(source, output)
    cli.chmod(0o755)
    # The publisher writes each variable as one JSON string.
    pairs = (line.partition(':')[::2] for line in (directory / 'release-images.vars.yaml').read_text().splitlines()
             if line.strip() and not line.startswith('#'))
    return json.loads((directory / 'release-manifest.json').read_bytes()), {key: json.loads(text) for key, text in pairs}


def restage(official, cli, destination):
    """Copy a published bundle with another CLI, using the release packaging code."""
    sys.path.insert(0, str(ROOT / 'scripts' / 'ci'))
    from release_assets import write_checksums

    destination.mkdir()
    for name in BUNDLE[1:3]:
        shutil.copyfile(official / name, destination / name)
    source = ROOT / 'aivision-cli'
    with tarfile.open(destination / ARCHIVE, 'w:gz') as archive:
        archive.add(cli, 'aiv')
        for path in (source / 'LICENSE', source / 'deploy/kubernetes/README.md',
                     *sorted((source / 'deploy/kubernetes/dependencies').glob('*.LICENSE'))):
            archive.add(path, path.relative_to(source))
    write_checksums(destination)


class UpgradeSmoke(Smoke):
    def sanitize(self, value):
        return super().sanitize(value).replace(str(self.runtime), '<runtime>')

    def immutable(self, path, enabled):
        self.run('chattr', ['sudo', '-n', 'chattr', '+i' if enabled else '-i', str(path)])

    def services(self, label):
        """Facts that no check may change. Start times keep Docker's precision."""
        names = [self.values[key] for key in CONTAINER_VARS]
        rows = json.loads(self.run(label, ['docker', 'container', 'inspect', *names]).stdout)
        return {component: {
            'id': row['Id'], 'started_at': row['State']['StartedAt'], 'image_id': row['Image'],
            'image': row['Config']['Image'], 'ports': row['HostConfig']['PortBindings'],
            'mounts': sorted([self.sanitize(mount['Destination']), mount.get('Name') or self.sanitize(mount['Source'])]
                             for mount in row['Mounts']),
        } for component, row in zip(COMPONENTS, rows)}


class Drill:
    def __init__(self, smoke, cli, bundle, state, volumes, summary):
        self.smoke, self.cli, self.bundle, self.state = smoke, cli, bundle, state
        self.volumes, self.summary = volumes, summary
        self.permanent = smoke.runtime / 'bin' / 'aiv'
        self.selectors = ['--namespace', smoke.values['NAMESPACE'], '--workdir', str(smoke.runtime / 'work')]

    def host(self, label):
        """Everything on the host that a dry run or a rejected upgrade must leave alone."""
        # Running services write to the metastore; lock files are the only
        # trace a rejected upgrade may leave.
        files = {str(path.relative_to(self.state)): [sha256(path), path.stat().st_mtime_ns]
                 for path in sorted(self.state.rglob('*'))
                 if path.is_file() and 'signoz-metastore' not in path.parts and not path.name.endswith('lock')}
        images = self.smoke.run(label + '-image-cache', ['docker', 'image', 'ls', '-aq', '--no-trunc']).stdout
        return {'services': self.smoke.services(label), 'volumes': self.volume_facts(label), 'files': files,
                'images': sorted(set(images.split())), 'cli': sha256(self.permanent)}

    def volume_facts(self, label):
        rows = self.smoke.run(label + '-volumes', ['docker', 'volume', 'inspect', '--format', '{{.Name}} {{.CreatedAt}}',
                                                  *self.volumes]).stdout
        return dict(row.split(' ', 1) for row in rows.splitlines())

    def private_settings(self):
        """Digest of every saved setting except the six that a release defines."""
        saved = json.loads((self.state / 'vars.json').read_bytes())
        kept = {key: value for key, value in saved.items() if key not in {*IMAGE_VARS.values(), IDENTITY}}
        return hashlib.sha256(json.dumps(kept, sort_keys=True).encode()).hexdigest()

    def record(self):
        return json.loads((self.state / 'upgrade' / 'upgrade-state.json').read_bytes())

    def command(self, *flags, bundle=None):
        return [str(self.cli), 'upgrade', '--from-dir', str(bundle or self.bundle), *self.selectors, *flags]

    def unchanged(self, name, flags, expected, *, bundle=None, success=True):
        """Run the CLI once and require the whole host to stay as it was."""
        before = self.host(name + '-before')
        result = self.smoke.run(name, self.command(*flags, bundle=bundle), check=False, timeout=300)
        if (result.returncode == 0) != success or any(text not in result.stdout for text in expected):
            raise AssertionError(f'{name}: exit {result.returncode} or an unexpected message; see {name}.log')
        if self.host(name + '-after') != before:
            raise AssertionError(f'{name} changed the host')
        self.summary['unchanged_host'].append({'case': name, 'exit_code': result.returncode, 'at': now()})
        return result.stdout

    def rejected(self, name, expected, bundle=None):
        for suffix, flag in (('dry-run', '--dry-run'), ('real', '--yes')):
            output = self.unchanged(f'reject-{name}-{suffix}', [flag], [expected], bundle=bundle, success=False)
        return output

    def failed(self, name, command, stage, expected):
        """Run an upgrade that must stop at one stage, and return the retry it prints."""
        result = self.smoke.run(name, command, check=False, timeout=1200)
        record = self.record()
        if result.returncode == 0 or expected not in result.stdout or record['stage'] != stage:
            raise AssertionError(f'{name}: expected a failure at {stage}; see {name}.log')
        self.summary['failures'].append({'case': name, 'stage': stage, 'exit_code': result.returncode, 'at': now()})
        return self.retry_command(result.stdout)

    def retry_command(self, output):
        lines = [line for line in output.splitlines() if ' upgrade --from-dir ' in line]
        if len(lines) != 1:
            raise AssertionError('the failure does not print one retry command')
        return [*shlex.split(lines[0]), '--yes']

    def kill_during_replacement(self):
        """SIGKILL the CLI once the first service runs the target image."""
        values, log = self.smoke.values, self.smoke.runtime / 'killed.log'
        target = self.smoke.run('kill-target', ['docker', 'image', 'inspect', '--format', '{{.Id}}', values['SIGNOZ_IMAGE']])
        print('[upgrade-killed]', flush=True)
        with log.open('w') as output:
            process = subprocess.Popen(self.command('--yes'), env=self.smoke.env, cwd=self.smoke.runtime, stdout=output,
                                       stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
            try:
                deadline = time.monotonic() + 600
                while True:
                    probe = subprocess.run(['docker', 'inspect', '--format', '{{.Image}} {{.State.Running}}',
                                            values['SIGNOZ_CONTAINER']], capture_output=True, text=True, check=False)
                    if probe.stdout.split() == [target.stdout.strip(), 'true']:
                        break
                    if process.poll() is not None or time.monotonic() > deadline:
                        raise AssertionError('the upgrade ended before it could be interrupted')
                    time.sleep(0.1)
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                code = process.wait()
                (self.smoke.out / 'upgrade-killed.log').write_text(self.smoke.sanitize(log.read_text()))
        time.sleep(3)  # requests already sent to the daemon may still finish
        running = self.smoke.run('killed-services', ['docker', 'ps', '--no-trunc', '--format', '{{.Image}}']).stdout.split()
        replaced = [name for name, key in zip(COMPONENTS[1:], IMAGE_VARS.values()) if values[key] in running]
        if code != -signal.SIGKILL or self.record()['stage'] != 'applying' or not 0 < len(replaced) < 5:
            raise AssertionError('the interruption did not leave a partly upgraded deployment')
        self.summary['failures'].append({'case': 'upgrade-killed', 'stage': 'applying', 'signal': 'SIGKILL',
                                         'services_on_target': replaced, 'at': now()})
        kept = self.state / 'upgrade' / 'kit'
        return [str(kept / 'aiv'), 'upgrade', '--from-dir', str(kept), *self.selectors, '--yes']


def component_builds(smoke, manifest, label):
    """Compare the build labels inside all five running images with the manifest."""
    result = {}
    for component, name in PRODUCTS.items():
        container = smoke.values[CONTAINER_VARS[COMPONENTS.index(component)]]
        image = smoke.run(f'{label}-{component}-image', ['docker', 'inspect', '--format', '{{.Image}}', container])
        raw = smoke.run(f'{label}-{component}-labels', ['docker', 'image', 'inspect', '--format',
                                                        '{{json .Config.Labels}}', image.stdout.strip()]).stdout
        if name not in manifest['component_builds']:
            # The data backend is an unlabelled copy of an upstream index.
            mirror = manifest['data_backend_mirror']
            if mirror['mirror_ref'] != smoke.values['SIGNOZ_IMAGE']:
                raise AssertionError('the data backend is not the manifest’s mirror')
            result[component] = {'upstream': mirror['upstream_ref']}
            continue
        labels, build = json.loads(raw) or {}, manifest['component_builds'][name]
        actual = {'product_version': labels.get('org.opencontainers.image.version'),
                  'source_sha': labels.get('org.opencontainers.image.revision'),
                  'build_id': labels.get('io.aivision.build-id')}
        if actual != {key: build[key] for key in actual}:
            raise AssertionError(f'{component} does not run the build in the manifest')
        result[component] = actual
    return result


def sign_in(smoke, trace, user, name):
    """Sign in from an empty session, then write a trace with the original credentials."""
    fresh = TraceCanary(smoke, name)
    fresh.management('/api/v1/auth/csrf')
    fresh.management('/api/v1/auth/login', {'email': trace.name + '@example.invalid',
                                            'password': smoke.values['SIGNOZ_USER_ROOT_PASSWORD']})
    if fresh.management('/api/v1/auth/me')['user']['user_uuid'] != user:
        raise AssertionError('the original account did not sign in')
    fresh.ingest_token, fresh.basic = trace.ingest_token, trace.basic
    fresh.write_trace()
    return fresh


def run(args, runtime, summary):
    (runtime / 'bin').mkdir()
    (runtime / 'target').mkdir()
    permanent, target_cli, bundle = runtime / 'bin' / 'aiv', runtime / 'target' / 'aiv', args.target_dir
    source, before = open_bundle(args.baseline_dir, permanent)
    if source['product_version'] != '0.7.1':
        raise ValueError('the baseline must be the public v0.7.1 release')
    rejected_bundles = {'baseline-bundle': args.baseline_dir}
    if args.target_cli:
        rejected_bundles['published-target-bundle'] = args.target_dir
        bundle = runtime / 'restaged'
        restage(args.target_dir, args.target_cli, bundle)
        summary['restaged'] = {
            'published_archive_sha256': sha256(args.target_dir / ARCHIVE), 'archive_sha256': sha256(bundle / ARCHIVE),
            'changed': [ARCHIVE, 'SHA256SUMS'], 'unchanged': list(BUNDLE[1:3])}
    manifest, after = open_bundle(bundle, target_cli)
    identity = ('product_version', 'channel', 'source_sha', 'build_id')
    summary['source'] = {key: source[key] for key in identity} | {'cli_sha256': sha256(permanent)}
    summary['target'] = {key: manifest[key] for key in identity} | {'cli_sha256': sha256(target_cli)}

    namespace = 'aiv-upgrade-' + uuid.uuid4().hex[:12]
    database, volumes = database_config('oceanbase', namespace)
    values = deployment_values(namespace, 'oceanbase', database) | before
    smoke = UpgradeSmoke(args.out, runtime, values)
    smoke.env['PATH'] = str(permanent.parent) + os.pathsep + smoke.env['PATH']
    state = runtime / 'work' / namespace / 'state'
    drill = Drill(smoke, target_cli, bundle, state, volumes, summary)
    host = smoke.run('docker', ['docker', 'version', '--format', '{{.Server.Os}}/{{.Server.Arch}} {{.Server.Version}}'])
    summary.update(namespace=namespace, host=f'{platform.system()} {platform.release()} {platform.machine()}',
                   docker=host.stdout.strip())
    if host.stdout.split()[0] != CANDIDATE_PLATFORM:
        raise ValueError('expected native linux/amd64 Docker')
    private_vars(runtime / 'private.yaml', values)
    for path in ('logs/be-runtime', 'logs/agentlens', 'state/signoz-metastore'):
        (runtime / 'work' / namespace / path).mkdir(parents=True)
    names, networks = [values[key] for key in CONTAINER_VARS], [values['DOCKER_NETWORK']]

    try:
        smoke.run('create-network', ['docker', 'network', 'create', values['DOCKER_NETWORK']])
        smoke.run('cast-baseline', ['aiv', 'cast', *drill.selectors, '--vars-file', str(runtime / 'private.yaml')], timeout=1800)
        smoke.healthy(['aiv', 'status', *drill.selectors], 'baseline-status')
        smoke.images('baseline-images', require_pinned=True)
        trace = TraceCanary(smoke, namespace)
        summary['source_builds'] = component_builds(smoke, source, 'baseline')
        trace.version()
        trace.ingest()
        user = trace.management('/api/v1/auth/me')['user']['user_uuid']
        old_trace = trace.read()
        diagnosis_record(smoke, write=True)
        database_identity = smoke.database_identity('baseline')
        summary['before'] = smoke.services('before')
        summary['volumes'], summary['private_settings_sha256'] = drill.volume_facts('before'), drill.private_settings()

        # Nothing below may stop a service until the images are complete.
        for name, directory in rejected_bundles.items():
            drill.rejected(name, 'does not support `aiv upgrade`', directory)
        missing = drill.rejected('missing-images', 'images are missing on this host')
        pulls = [line.split() for line in missing.splitlines() if line.strip().startswith('docker pull ')]
        if [pull[2] for pull in pulls] != [after[key] for key in IMAGE_VARS.values()]:
            raise AssertionError('the missing images are not the five target services')
        for component, pull in zip(COMPONENTS[1:], pulls):
            smoke.run('pull-' + component, pull, timeout=1200)
        saved = (state / 'vars.json').read_bytes()
        history = json.loads(saved)['AIVISION_NATIVE_TRACE_HISTORY_START'].encode()
        (state / 'vars.json').write_bytes(saved.replace(history, b'2020-01-01T00:00:00Z'))
        drill.rejected('changed-setting', 'AIVISION_NATIVE_TRACE_HISTORY_START')
        (state / 'vars.json').write_bytes(saved)
        plan = drill.unchanged('dry-run', ['--dry-run'], [
            namespace, f"{source['product_version']} -> {manifest['product_version']}", 'nothing was changed'])
        summary['dry_run'] = smoke.sanitize(plan).splitlines()

        values.update({key: after[key] for key in (*IMAGE_VARS.values(), IDENTITY)})
        command = drill.command('--yes')
        # Preflight passes, because the directory stays writable. Only the
        # final rename over the permanent CLI fails.
        smoke.immutable(permanent, True)
        summary['upgrade_started_at'] = now()
        if args.interrupt:
            command = drill.kill_during_replacement()
            drill.unchanged('interrupted-dry-run', ['--dry-run'], ['stage applying', 'nothing was changed'])
            smoke.immutable(state / 'vars.json', True)
            command = drill.failed('resume-unsaved-settings', command, 'applying', 'persist variable overrides')
            smoke.immutable(state / 'vars.json', False)
            saved_late = smoke.services('settings-not-saved')
        retry = drill.failed('upgrade', command, 'cli_replace', 'only the permanent CLI was not replaced')
        summary['upgraded_at'] = now()
        upgraded = summary['after'] = smoke.services('after')
        if args.interrupt and upgraded != saved_late:
            raise AssertionError('saving the settings again restarted a service')
        if sha256(permanent) != summary['source']['cli_sha256']:
            raise AssertionError('the failed replacement changed the permanent CLI')

        summary['health'] = smoke.healthy([str(target_cli), 'status', *drill.selectors], 'target-status')
        smoke.images('target-images', require_pinned=True)
        summary['target_builds'] = component_builds(smoke, manifest, 'target')
        summary['version_api'] = trace.version()
        for component, old in summary['before'].items():
            new = upgraded[component]
            if old['ports'] != new['ports'] or new['id'] == old['id']:
                raise AssertionError(f'{component} was not replaced on its original ports')
            if (old['image_id'] == new['image_id']) != (component == 'database'):
                raise AssertionError(f'{component} runs an unexpected image')
        if (smoke.database_identity('target') != database_identity
                or drill.volume_facts('after') != summary['volumes']):
            raise AssertionError('the database volumes or the organization changed')
        if drill.private_settings() != summary['private_settings_sha256']:
            raise AssertionError('a private setting changed')
        fresh = sign_in(smoke, trace, user, namespace + '-after')
        fresh_trace = fresh.read()
        fresh.trace_id, fresh.span_id, fresh.expected_spans = trace.trace_id, trace.span_id, trace.expected_spans
        fresh.name = trace.name
        if fresh.read() != old_trace:
            raise AssertionError('the old trace changed')
        diagnosis_record(smoke)
        summary['data'] = {'original_account_signed_in': True, 'old_trace': old_trace, 'new_trace': fresh_trace,
                           'diagnosis_record_retained': True}

        drill.unchanged('pending-dry-run', ['--dry-run'], ['Pending: replace the permanent CLI'])
        smoke.immutable(permanent, False)
        summary['retry_started_at'] = now()
        smoke.run('retry', retry, timeout=600)
        summary['retried_at'], summary['after_retry'] = now(), smoke.services('after-retry')
        if summary['after_retry'] != upgraded:
            raise AssertionError('the retry replaced or restarted a service')
        installed = smoke.run('installed-cli', ['aiv', '--version']).stdout.strip()
        if (sha256(permanent) != summary['target']['cli_sha256'] or drill.record()['stage'] != 'completed'
                or installed != 'aiv ' + manifest['product_version']):
            raise AssertionError('the retry did not install the target CLI')
        summary['installed_cli'] = {'version': installed, 'sha256': sha256(permanent)}
        drill.cli = permanent
        drill.unchanged('second-run', ['--yes'], ['Nothing was changed'])
        smoke.healthy(['aiv', 'status', *drill.selectors], 'final-status')
        if trace.read() != old_trace:
            raise AssertionError('the old trace is unreadable after the retry')
    except Exception as error:
        raise RuntimeError(smoke.sanitize(error)) from error
    finally:
        for path in (permanent, state / 'vars.json'):
            subprocess.run(['sudo', '-n', 'chattr', '-i', str(path)], check=False, stderr=subprocess.DEVNULL)
        if summary.get('after_retry') is None:
            for name in names:
                smoke.run('logs-' + name, ['docker', 'logs', '--tail', '80', name], check=False)
        # Also covers a first cast that failed before it saved its settings.
        smoke.env.update({'AIV_VAR_' + key: str(value) for key, value in values.items()})
        summary['cleanup_errors'] = smoke.cleanup(
            [str(target_cli), 'destroy', *drill.selectors, '--purge', '-y'], names, volumes, networks)
        leaks = [path.name for path in args.out.iterdir() if smoke.sanitize(path.read_text()) != path.read_text()]
        for name in leaks:
            (args.out / name).unlink()
        summary['redaction_errors'] = leaks
    if summary['cleanup_errors'] or summary['redaction_errors']:
        raise RuntimeError('cleanup or redaction did not complete')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--baseline-dir', type=Path, required=True)
    parser.add_argument('--target-dir', type=Path, required=True)
    parser.add_argument('--target-cli', type=lambda path: Path(path).resolve())
    parser.add_argument('--interrupt', action='store_true')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    args.baseline_dir, args.target_dir, args.out = (
        path.resolve() for path in (args.baseline_dir, args.target_dir, args.out))
    if platform.system() != 'Linux' or platform.machine() != 'x86_64':
        parser.error('run this on a disposable native Linux amd64 host')
    handle_termination()
    args.out.mkdir(parents=True)
    summary = {'status': 'failed', 'scenario': 'interrupted' if args.interrupt else 'cli-replacement',
               'started_at': now(), 'unchanged_host': [], 'failures': []}
    with tempfile.TemporaryDirectory(prefix='aiv-upgrade-', ignore_cleanup_errors=True) as runtime:
        try:
            run(args, Path(runtime).resolve(), summary)
            summary['status'] = 'passed'
        except Exception as error:
            summary['error'] = f'{type(error).__name__}: {error}'
    summary['finished_at'] = now()
    evidence = json.dumps(summary, indent=2)
    (args.out / 'summary.json').write_text(evidence + '\n')
    print(evidence)
    return 0 if summary['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
