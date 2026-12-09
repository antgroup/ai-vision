import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import {
  isManagedObservabilityPlugin,
  managedObservabilityProfile,
  updatePluginConfig,
  updateReplayConfig,
  writeJsonTransaction,
} from './register-opencode-plugin.mjs';

const root = mkdtempSync(join(tmpdir(), 'opencode-plugin-registration-'));
const configPath = join(root, 'opencode.json');
writeFileSync(configPath, JSON.stringify({
  model: 'test/model',
  plugin: [
    'other-plugin',
    'observ-opencode',
    ['file:///tmp/opencode-replay@local/dist/index.js', { old: true }],
  ],
}));

const selectedReplay = 'file:///tmp/opencode-replay@local/node_modules/opencode-replay/dist/index.js';
const plugins = updatePluginConfig(configPath, 'replay', selectedReplay);
assert.deepEqual(plugins, ['other-plugin', 'observ-opencode', selectedReplay]);
assert.equal(isManagedObservabilityPlugin('my-observ-opencode-helper'), false);
assert.equal(isManagedObservabilityPlugin('observ-opencode@0.3.2'), true);
assert.equal(isManagedObservabilityPlugin(selectedReplay), true);
assert.equal(managedObservabilityProfile('observ-opencode@0.3.2'), 'production');
assert.equal(managedObservabilityProfile(selectedReplay), 'replay');
assert.equal(JSON.parse(readFileSync(configPath, 'utf8')).model, 'test/model');

updatePluginConfig(configPath, 'replay', selectedReplay);
assert.deepEqual(JSON.parse(readFileSync(configPath, 'utf8')).plugin, ['other-plugin', 'observ-opencode', selectedReplay]);

const selectedProduction = 'file:///tmp/observ-opencode@latest/node_modules/observ-opencode/dist/index.js';
updatePluginConfig(configPath, 'production', selectedProduction);
assert.deepEqual(JSON.parse(readFileSync(configPath, 'utf8')).plugin, ['other-plugin', selectedReplay, selectedProduction]);

const replayConfigPath = join(root, 'opencode-replay.json');
writeFileSync(replayConfigPath, JSON.stringify({ debug: true, replayDir: '/tmp/replays' }));
const replayConfig = updateReplayConfig(replayConfigPath, '/tmp/transcripts');
assert.deepEqual(replayConfig, {
  debug: true,
  replayDir: '/tmp/replays',
  captureEnabled: true,
  sessionDir: '/tmp/transcripts',
});

const removedReplay = updatePluginConfig(configPath, 'replay', undefined);
assert.deepEqual(removedReplay, ['other-plugin', selectedProduction]);
assert.equal(JSON.parse(readFileSync(configPath, 'utf8')).model, 'test/model');

const legacyConfigPath = join(root, 'config.json');
writeFileSync(legacyConfigPath, JSON.stringify({ plugin: [selectedProduction, selectedReplay, 'legacy-other'] }));
updatePluginConfig(configPath, 'replay', selectedReplay);
const script = join(dirname(fileURLToPath(import.meta.url)), 'register-opencode-plugin.mjs');
const uninstall = spawnSync(process.execPath, [
  script,
  '--profile', 'replay',
  '--remove', 'true',
  '--config', configPath,
  '--legacy-config', legacyConfigPath,
], { encoding: 'utf8' });
assert.equal(uninstall.status, 0, uninstall.stderr);
assert.deepEqual(JSON.parse(readFileSync(configPath, 'utf8')).plugin, ['other-plugin', selectedProduction]);
assert.deepEqual(JSON.parse(readFileSync(legacyConfigPath, 'utf8')).plugin, [selectedProduction, 'legacy-other']);

const serverPlugin = { package: 'observ-opencode', options: { standaloneConfigPath: '/tmp/settings.json' } };
const otherServerPlugin = { package: 'other-server-plugin' };
writeFileSync(configPath, JSON.stringify({ plugins: [serverPlugin, otherServerPlugin] }));
writeFileSync(legacyConfigPath, JSON.stringify({ plugin: [selectedProduction, 'legacy-other'], plugins: [serverPlugin] }));
const uninstallProduction = spawnSync(process.execPath, [
  script,
  '--profile', 'production',
  '--remove', 'true',
  '--config', configPath,
  '--legacy-config', legacyConfigPath,
  '--standalone-config', '/tmp/settings.json',
], { encoding: 'utf8' });
assert.equal(uninstallProduction.status, 0, uninstallProduction.stderr);
assert.deepEqual(JSON.parse(readFileSync(configPath, 'utf8')), { plugins: [otherServerPlugin] });
assert.deepEqual(JSON.parse(readFileSync(legacyConfigPath, 'utf8')), { plugin: ['legacy-other'] });

const jsoncPath = join(root, 'custom.jsonc');
for (const prefix of ['', '\uFEFF']) {
  writeFileSync(jsoncPath, prefix);
  assert.deepEqual(updatePluginConfig(jsoncPath, 'production', selectedProduction), [selectedProduction]);
  const updated = readFileSync(jsoncPath, 'utf8');
  assert.equal(updated.startsWith('\uFEFF'), Boolean(prefix));
  assert.deepEqual(JSON.parse(updated.slice(prefix.length)), { plugin: [selectedProduction] });
}

if (process.platform !== 'win32') {
  writeFileSync(jsoncPath, '{"plugin":[]}');
  chmodSync(jsoncPath, 0o640);
  const previousUmask = process.umask(0o077);
  try {
    updatePluginConfig(jsoncPath, 'production', selectedProduction);
  } finally {
    process.umask(previousUmask);
  }
  assert.equal(statSync(jsoncPath).mode & 0o777, 0o640);
}

for (const { source, existing, preserved } of [
  { source: '{/* comment only */"plugin":[]}', existing: [], preserved: /\/\* comment only \*\// },
  { source: '{"plugin":["other-plugin",],}', existing: ['other-plugin'], preserved: /,\s*\],\s*}/ },
  { source: '{\r\n\t// no plugin property\r\n}', existing: [], preserved: /\r\n\t\/\/ no plugin property\r\n/ },
  { source: '\uFEFF{"plugin":[]}', existing: [], preserved: /^\uFEFF/ },
]) {
  writeFileSync(jsoncPath, source);
  assert.deepEqual(updatePluginConfig(jsoncPath, 'production', selectedProduction), [...existing, selectedProduction]);
  const updated = readFileSync(jsoncPath, 'utf8');
  assert.match(updated, preserved);
  updatePluginConfig(jsoncPath, 'production', selectedProduction);
  assert.equal(readFileSync(jsoncPath, 'utf8'), updated);
}

const overrides = String.raw`{"endpoint":"https://example.test/*path*/,]","value":"quoted \"//\"", "plugin":[true,], "large":9007199254740993,}`;
const otherPlugin = `[
      "other-plugin", /* option description */
      {"url":"https://example.test",},
    ]`;
const original = `{
  // provider settings
  "overrides": ${overrides},
  "plugin": [
    "observ-opencode@0.1.0",
    // third-party plugin
    ${otherPlugin},
    "opencode-replay",
    "observ-opencode@0.2.0", // collector slot
  ],
}`;
writeFileSync(configPath, original);
assert.deepEqual(updatePluginConfig(configPath, 'production', selectedProduction), [
  ['other-plugin', { url: 'https://example.test' }], 'opencode-replay', selectedProduction,
]);
const jsoncUpdated = readFileSync(configPath, 'utf8');
assert.ok(jsoncUpdated.includes(overrides));
assert.ok(jsoncUpdated.includes(otherPlugin));
for (const comment of ['provider settings', 'third-party plugin', 'collector slot']) {
  assert.ok(jsoncUpdated.includes(`// ${comment}`));
}
updatePluginConfig(configPath, 'production', selectedProduction);
assert.equal(readFileSync(configPath, 'utf8'), jsoncUpdated);

for (const invalid of [
  '{"plugin":[],,}', '{"plugin":[,]}', '{,}',
  '{"plugin":[1/* comment */2]}', '{"plugin":[]} /* never closed',
  '{"plugin":["sensitive-sentinel""unseparated"]}', '[]', '{"plugin":true}',
]) {
  writeFileSync(jsoncPath, invalid);
  assert.throws(() => updatePluginConfig(jsoncPath, 'production', selectedProduction), error => {
    assert.doesNotMatch(error.message, /sensitive-sentinel/);
    return true;
  });
  assert.equal(readFileSync(jsoncPath, 'utf8'), invalid);
}

const managedDir = join(root, 'profile with spaces', 'aivision', 'opencode');
const productionDir = join(managedDir, 'versions', '0.4.0-0123456789ab', 'observ-opencode');
mkdirSync(productionDir, { recursive: true });
const staleDir = join(managedDir, 'versions', '0.3.0-abcdef012345', 'observ-opencode');
const staleEntry = join(staleDir, 'dist', 'index.js');
const staleUrl = pathToFileURL(staleEntry).href;
const previousManagedDir = join(root, 'custom config target', 'aivision', 'opencode');
const previousDir = join(previousManagedDir, 'versions', '0.3.0-abcdef012345', 'observ-opencode');
const previousUrl = pathToFileURL(join(previousDir, 'dist', 'index.js')).href;
const previousServer = { package: pathToFileURL(previousDir).href };
const previousFormatter = pathToFileURL(join(previousDir, 'formatter.js')).href;
const projectEntry = 'projects/observ-opencode/formatter.js';
mkdirSync(dirname(join(root, projectEntry)), { recursive: true });
writeFileSync(join(root, projectEntry), '');
const thirdPartyEntry = [projectEntry, { format: true }];
const thirdPartyServer = { package: pathToFileURL(join(root, projectEntry)).href, options: { format: true } };
const primaryEntries = [thirdPartyEntry, previousFormatter, previousUrl].map(entry => JSON.stringify(entry));
const primary = original
  .replace('"opencode-replay",', `"opencode-replay",\n    ${primaryEntries.join(',\n    ')},`)
  .replace(/\n}$/, `\n  "plugins": [${JSON.stringify(previousServer)}],\n}`);
writeFileSync(configPath, primary);
const extraLegacyPath = join(root, 'opencode-legacy.jsonc');
const legacyPlugins = [
  thirdPartyEntry,
  previousUrl,
  'legacy-other',
  join(staleDir, 'formatter.js'),
  join(managedDir, 'versions', 'local-workspace', 'observ-opencode', 'dist', 'index.js'),
  join(root, 'other-profile', 'aivision', 'opencode', 'versions', '0.3.0-abcdef012345', 'observ-opencode'),
  `${staleUrl}?debug`,
  `${staleUrl}#source`,
  'observ-opencode@alias/nested',
];
writeFileSync(legacyConfigPath, JSON.stringify({ plugin: ['observ-opencode', staleUrl, staleEntry, ...legacyPlugins] }));
const staleServer = { package: pathToFileURL(staleDir).href, options: { standaloneConfigPath: 'old-settings.json' } };
const legacyServers = [staleServer, thirdPartyServer, previousServer].map(entry => JSON.stringify(entry));
writeFileSync(extraLegacyPath, `{/* other version */"plugins":[${legacyServers.join(',')},],}`);
const registerV2Args = [
  script, '--profile', 'production', '--entry', productionDir, '--config', configPath,
  '--standalone-config', '/tmp/settings.json', '--managed-dir', managedDir,
  '--previous-managed-dir', previousManagedDir,
  '--legacy-config', legacyConfigPath, '--legacy-config', extraLegacyPath,
  '--legacy-config', legacyConfigPath, '--legacy-config', configPath,
];
const registerV2 = spawnSync(process.execPath, registerV2Args, { encoding: 'utf8' });
assert.equal(registerV2.status, 0, registerV2.stderr);
const v2Updated = readFileSync(configPath, 'utf8');
assert.match(v2Updated, /"plugins":\s*\[.*"standaloneConfigPath":"\/tmp\/settings.json"/);
assert.ok(v2Updated.includes(otherPlugin));
assert.ok(v2Updated.includes(JSON.stringify(thirdPartyEntry)));
assert.ok(v2Updated.includes(JSON.stringify(previousFormatter)));
assert.ok(!v2Updated.includes(JSON.stringify(previousUrl)));
assert.ok(!v2Updated.includes(JSON.stringify(previousServer)));
assert.doesNotMatch(v2Updated, /observ-opencode@0\./);
assert.deepEqual(JSON.parse(readFileSync(legacyConfigPath, 'utf8')), { plugin: legacyPlugins });
const extraLegacyUpdated = readFileSync(extraLegacyPath, 'utf8');
assert.match(extraLegacyUpdated, /\/\* other version \*\//);
assert.ok(extraLegacyUpdated.includes(JSON.stringify(thirdPartyServer)));
assert.ok(extraLegacyUpdated.includes(JSON.stringify(previousServer)));
assert.ok(!extraLegacyUpdated.includes(JSON.stringify(staleServer)));
const reinstallV2 = spawnSync(process.execPath, registerV2Args, { encoding: 'utf8' });
assert.equal(reinstallV2.status, 0, reinstallV2.stderr);
assert.equal(readFileSync(configPath, 'utf8'), v2Updated);

const malformedPrimary = '{"plugin":/* sensitive-sentinel */[,]}';
const legacyJsonc = '{/* legacy settings */"plugin":["opencode-replay",],}';
const replayBefore = readFileSync(replayConfigPath, 'utf8');
writeFileSync(configPath, malformedPrimary);
writeFileSync(legacyConfigPath, legacyJsonc);
const invalidRegistration = spawnSync(process.execPath, [
  script, '--profile', 'replay', '--entry', productionDir,
  '--config', configPath, '--legacy-config', legacyConfigPath,
  '--replay-config', replayConfigPath, '--session-dir', '/tmp/new-transcripts',
], { encoding: 'utf8' });
assert.equal(invalidRegistration.status, 1, invalidRegistration.stderr);
assert.match(invalidRegistration.stderr, /invalid configuration syntax/);
assert.doesNotMatch(invalidRegistration.stderr, /sensitive-sentinel/);
assert.equal(readFileSync(configPath, 'utf8'), malformedPrimary);
assert.equal(readFileSync(legacyConfigPath, 'utf8'), legacyJsonc);
assert.equal(readFileSync(replayConfigPath, 'utf8'), replayBefore);

const transactionA = join(root, 'transaction-a.json');
const transactionB = join(root, 'transaction-b.json');
writeFileSync(transactionA, '{"value":"original-a"}\n');
writeFileSync(transactionB, '{"value":"original-b"}\n');
assert.throws(() => writeJsonTransaction([
  { path: transactionA, value: { value: 'new-a' } },
  { path: transactionB, value: { value: 'new-b' } },
], {
  beforePromote: (_path, index) => {
    if (index === 1) throw new Error('injected promotion failure');
  },
}), /injected promotion failure/);
assert.equal(readFileSync(transactionA, 'utf8'), '{"value":"original-a"}\n');
assert.equal(readFileSync(transactionB, 'utf8'), '{"value":"original-b"}\n');

console.log('plugin registration tests passed');
