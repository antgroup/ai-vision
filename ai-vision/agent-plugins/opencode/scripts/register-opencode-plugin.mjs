#!/usr/bin/env node

import {
  chmodSync,
  existsSync,
  mkdirSync,
  readFileSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs';
import { dirname, isAbsolute, relative, resolve, sep } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { isDeepStrictEqual } from 'node:util';

function parseJsonObject(path, text) {
  let parsed;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new Error(`${path}: invalid configuration syntax`);
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error(`${path}: configuration root must be a JSON object`);
  }
  return parsed;
}

function readJsonObject(path) {
  return existsSync(path) ? parseJsonObject(path, readFileSync(path, 'utf8')) : {};
}

function parseHostConfig(path, text) {
  const pattern = /[ \t\r\n]+|\/\/[^\r\n]*|\/\*[\s\S]*?\*\/|"(?:[^"\\]|\\[\s\S])*"|[{}[\],:]|[^{}[\],:"/ \t\r\n]+/y;
  if (text.startsWith('\uFEFF')) pattern.lastIndex = 1;
  const tokens = [];
  const containers = [];
  while (pattern.lastIndex < text.length) {
    const match = pattern.exec(text);
    if (!match) throw new Error(`${path}: invalid configuration syntax`);
    const value = match[0];
    if (/^[ \t\r\n/]/.test(value)) continue;
    const index = tokens.length;
    tokens.push({ value, index, start: match.index, end: pattern.lastIndex });
    if (value === '[' || value === '{') containers.push(tokens[index]);
    if (value === ']' || value === '}') {
      const open = containers.pop();
      if (open) open.closeIndex = index;
    }
  }

  // Validate with strict JSON after removing only comments and trailing commas.
  // Spaces prevent separated tokens such as 1 /* comment */ 2 from joining.
  const normalized = tokens.map((token, index) => {
    const previous = tokens[index - 1]?.value;
    const next = tokens[index + 1]?.value;
    if (token.value === ',' && (next === ']' || next === '}') &&
        previous && !['[', '{', ',', ':'].includes(previous)) {
      return '';
    }
    return token.value;
  }).join(' ');
  return { tokens, config: parseJsonObject(path, normalized) };
}

function readContainer(tokens, open) {
  const items = [];
  const isObject = open.value === '{';
  for (let index = open.index + 1; index < open.closeIndex;) {
    const first = tokens[index];
    const value = tokens[index + (isObject ? 2 : 0)];
    const last = tokens[value.closeIndex ?? value.index];
    const comma = tokens[last.index + 1]?.value === ',' ? tokens[last.index + 1] : undefined;
    const key = isObject ? JSON.parse(first.value) : undefined;
    items.push({ start: first.start, end: last.end, value, comma, key });
    index = last.index + (comma ? 2 : 1);
  }
  return { items, close: tokens[open.closeIndex] };
}

function lineIndent(text, offset) {
  const lineStart = Math.max(text.lastIndexOf('\n', offset - 1), text.lastIndexOf('\r', offset - 1)) + 1;
  const prefix = text.slice(lineStart, offset);
  return /^[ \t]*$/.test(prefix) ? prefix : undefined;
}

function formatAddedItems(text, { items, close }, added, trailingComma) {
  const suffix = trailingComma ? ',' : '';
  const closeIndent = lineIndent(text, close.start);
  if (closeIndent === undefined) {
    const space = /[ \t[{]/.test(text[close.start - 1]) ? '' : ' ';
    return `${space}${added.join(', ')}${suffix}`;
  }
  const newline = text.match(/\r\n|\n|\r/)?.[0] ?? '\n';
  const itemIndent = items.map(item => lineIndent(text, item.start))
    .find(indent => indent?.startsWith(closeIndent)) ?? `${closeIndent}  `;
  const separator = `,${newline}${itemIndent}`;
  return `${itemIndent.slice(closeIndent.length)}${added.join(separator)}${suffix}${newline}${closeIndent}`;
}

function containerEdits(text, container, changes, added = []) {
  const { items, close } = container;
  const edits = [];
  const trailingComma = Boolean(items.at(-1)?.comma);
  const lastKept = items.filter(item => changes.get(item) !== null).at(-1);
  for (const item of items) {
    const change = changes.get(item);
    if (change === null) {
      edits.push({ start: item.start, end: item.end, text: '' });
    } else if (change !== undefined) {
      edits.push({ start: item.value.start, end: item.end, text: change });
    }

    const needsComma = change !== null && (item !== lastKept || added.length > 0 || trailingComma);
    if (item.comma && !needsComma) {
      edits.push({ start: item.comma.start, end: item.comma.end, text: '' });
    } else if (!item.comma && needsComma) {
      edits.push({ start: item.end, end: item.end, text: ',' });
    }
  }
  if (added.length) {
    edits.push({ start: close.start, end: close.start, text: formatAddedItems(text, container, added, trailingComma) });
  }
  return edits;
}

function arrayEdits(text, container, current, next) {
  // Profile updates retain existing entries in order and optionally append one.
  // Keep their original text so other plugins' comments and options survive.
  const changes = new Map();
  let nextIndex = 0;
  for (const [index, item] of container.items.entries()) {
    if (nextIndex < next.length && current[index] === next[nextIndex]) nextIndex += 1;
    else changes.set(item, null);
  }
  const added = next.slice(nextIndex).map(value => JSON.stringify(value));
  const lastItem = container.items.at(-1);
  if (added.length === 1 && changes.get(lastItem) === null) {
    changes.set(lastItem, added.pop());
  }
  return containerEdits(text, container, changes, added);
}

function prepareHostConfigUpdate(path, updateConfig) {
  if (!existsSync(path)) return { path, value: updateConfig({}) };
  const bytes = readFileSync(path);
  let text;
  try {
    text = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes);
  } catch {
    throw new Error(`${path}: configuration must be UTF-8`);
  }
  if (!text || text === '\uFEFF') {
    const value = updateConfig({});
    if (Object.keys(value).length === 0) return { path, value, unchanged: true };
    return { path, value, content: `${text}${JSON.stringify(value, null, 2)}\n` };
  }
  const { tokens, config } = parseHostConfig(path, text);
  const value = updateConfig(config);
  const root = readContainer(tokens, tokens[0]);
  const changes = new Map();
  const added = [];
  const edits = [];
  for (const key of ['plugin', 'plugins']) {
    if (isDeepStrictEqual(config[key], value[key])) continue;
    const properties = root.items.filter(item => item.key === key);
    const property = properties.at(-1);
    if (!Object.hasOwn(value, key)) {
      for (const item of properties) changes.set(item, null);
    } else if (!property) {
      added.push(`${JSON.stringify(key)}: ${JSON.stringify(value[key])}`);
    } else if (Array.isArray(config[key])) {
      edits.push(...arrayEdits(text, readContainer(tokens, property.value), config[key], value[key]));
    } else {
      changes.set(property, JSON.stringify(value[key]));
    }
  }
  edits.push(...containerEdits(text, root, changes, added));
  // Stable sorting keeps a new comma before a new item at the same offset.
  edits.sort((left, right) => left.start - right.start);
  const parts = [];
  let offset = 0;
  for (const edit of edits) {
    parts.push(text.slice(offset, edit.start), edit.text);
    offset = edit.end;
  }
  parts.push(text.slice(offset));
  const content = parts.join('');
  const updated = content === text ? config : parseHostConfig(path, content).config;
  if (!isDeepStrictEqual(updated, value)) {
    throw new Error(`${path}: could not update plugin configuration`);
  }
  return { path, value, content, unchanged: content === text };
}

export function writeJsonTransaction(updates, options = {}) {
  const seen = new Set();
  const entries = [];

  try {
    for (let index = 0; index < updates.length; index += 1) {
      const { path, value, content, unchanged } = updates[index];
      if (seen.has(path)) throw new Error(`Duplicate transaction path: ${path}`);
      seen.add(path);
      if (unchanged) continue;
      mkdirSync(dirname(path), { recursive: true });
      const hadOriginal = existsSync(path);
      const mode = hadOriginal ? statSync(path).mode & 0o7777 : 0o600;
      const temporary = `${path}.tmp-${process.pid}-${index}`;
      const backup = `${path}.bak-${process.pid}-${index}`;
      entries.push({ path, temporary, backup, hadOriginal, promoted: false });
      writeFileSync(temporary, content ?? `${JSON.stringify(value, null, 2)}\n`, { mode });
      // Creation applies the umask, so restore an existing file's exact mode.
      if (hadOriginal && process.platform !== 'win32') chmodSync(temporary, mode);
    }
  } catch (error) {
    for (const entry of entries) rmSync(entry.temporary, { force: true });
    throw error;
  }

  try {
    for (let index = 0; index < entries.length; index += 1) {
      const entry = entries[index];
      if (entry.hadOriginal) renameSync(entry.path, entry.backup);
      options.beforePromote?.(entry.path, index);
      renameSync(entry.temporary, entry.path);
      entry.promoted = true;
    }
  } catch (error) {
    const rollbackErrors = [];
    for (const entry of [...entries].reverse()) {
      try {
        if (entry.promoted) rmSync(entry.path, { force: true });
        if (existsSync(entry.backup)) renameSync(entry.backup, entry.path);
        rmSync(entry.temporary, { force: true });
      } catch (rollbackError) {
        rollbackErrors.push(rollbackError);
      }
    }
    if (rollbackErrors.length > 0) {
      throw new AggregateError([error, ...rollbackErrors], 'Configuration transaction and rollback failed');
    }
    throw error;
  }

  for (const entry of entries) {
    try {
      rmSync(entry.backup, { force: true });
    } catch (error) {
      console.error(`[opencode] committed config but could not remove backup ${entry.backup}: ${error}`);
    }
  }
}

function pluginModule(entry) {
  if (typeof entry === 'string') return entry;
  if (Array.isArray(entry) && typeof entry[0] === 'string') return entry[0];
  if (entry && typeof entry.package === 'string') return entry.package;
  return undefined;
}

export function isManagedObservabilityPlugin(entry) {
  return managedObservabilityProfile(entry) !== undefined;
}

export function managedObservabilityProfile(entry) {
  const module = pluginModule(entry);
  if (!module) return undefined;
  const normalized = module.replaceAll('\\', '/');
  const segments = normalized.split('/');
  if (segments.some(segment => segment === 'opencode-replay' || segment.startsWith('opencode-replay@'))) {
    return 'replay';
  }
  if (segments.some(segment => segment === 'observ-opencode' || segment.startsWith('observ-opencode@'))) {
    return 'production';
  }
  return undefined;
}

function hostedManagedProfile(entry, managedDir) {
  const module = pluginModule(entry);
  if (!module) return undefined;
  if (/^observ-opencode(?:@[^@/\\\s?#]+)?$/.test(module)) return 'production';

  let path = module;
  if (/^file:/i.test(module)) {
    try {
      const url = new URL(module);
      if (/[?#]/.test(url.href)) return undefined;
      path = fileURLToPath(url);
    } catch {
      return undefined;
    }
  }
  if (!isAbsolute(path)) return undefined;

  // The hosted installer owns only these versioned package and entry paths.
  const [versions, version, packageName, ...entryPath] = relative(managedDir, path).split(sep);
  if (versions === 'versions' && /^.+-[a-f0-9]{12}$/.test(version) && packageName === 'observ-opencode' &&
      (entryPath.length === 0 || entryPath.join('/') === 'dist/index.js')) {
    return 'production';
  }
  return undefined;
}

export function pluginConfigWithProfile(config, profile, selectedEntry, managedProfile = managedObservabilityProfile) {
  const plugins = config.plugin ?? [];
  if (!Array.isArray(plugins)) {
    throw new Error('plugin must be an array');
  }
  return {
    ...config,
    plugin: [
      ...plugins.filter(entry => managedProfile(entry) !== profile),
      ...(selectedEntry ? [selectedEntry] : []),
    ],
  };
}

export function updatePluginConfig(path, profile, selectedEntry) {
  const update = prepareHostConfigUpdate(path, config => pluginConfigWithProfile(config, profile, selectedEntry));
  writeJsonTransaction([update]);
  return update.value.plugin;
}

function productionConfig(config, managedProfile, entry, standaloneConfigPath) {
  const isProduction = plugin => managedProfile(plugin) === 'production';
  if (entry && standaloneConfigPath) {
    const plugins = config.plugins ?? [];
    if (!Array.isArray(plugins)) throw new Error('plugins must be an array');
    return {
      ...(config.plugin === undefined ? config : pluginConfigWithProfile(config, 'production', undefined, managedProfile)),
      plugins: [
        ...plugins.filter(plugin => !isProduction(plugin)),
        { package: entry, options: { standaloneConfigPath } },
      ],
    };
  }
  const updated = config.plugin !== undefined || entry
    ? pluginConfigWithProfile(config, 'production', entry, managedProfile)
    : { ...config };
  if (Array.isArray(updated.plugins) && updated.plugins.some(isProduction)) {
    updated.plugins = updated.plugins.filter(plugin => !isProduction(plugin));
    if (!updated.plugins.length) delete updated.plugins;
  }
  return updated;
}

export function replayConfigWithSession(config, sessionDir) {
  const { enableTelemetry: _legacyEnableTelemetry, ...current } = config;
  return { ...current, captureEnabled: true, sessionDir };
}

export function updateReplayConfig(path, sessionDir) {
  const config = replayConfigWithSession(readJsonObject(path), sessionDir);
  writeJsonTransaction([{ path, value: config }]);
  return config;
}

function parseArgs(argv) {
  const result = { 'legacy-config': [] };
  for (let index = 0; index < argv.length; index += 2) {
    const flag = argv[index];
    const value = argv[index + 1];
    if (!flag?.startsWith('--') || value === undefined) {
      throw new Error(`Invalid arguments near ${flag ?? '<end>'}`);
    }
    const name = flag.slice(2);
    if (name === 'legacy-config') result[name].push(value);
    else result[name] = value;
  }
  return result;
}

function main() {
  const args = parseArgs(process.argv.slice(2));
  const profile = args.profile;
  if (profile !== 'production' && profile !== 'replay') {
    throw new Error('--profile must be production or replay');
  }
  if (profile !== 'production' && args['standalone-config']) {
    throw new Error('--standalone-config requires the production profile');
  }
  if (args['previous-managed-dir'] && (profile !== 'production' || !args['managed-dir'])) {
    throw new Error('--previous-managed-dir requires the production profile and --managed-dir');
  }
  const remove = args.remove === 'true';
  if (!args.config || (!remove && !args.entry)) {
    throw new Error('--config is required; --entry is also required unless --remove true is used');
  }

  const selectedEntry = remove ? undefined : (() => {
    const entryPath = resolve(args.entry);
    if (!existsSync(entryPath)) throw new Error(`Plugin entry does not exist: ${entryPath}`);
    return pathToFileURL(entryPath).href;
  })();
  const configPath = resolve(args.config);
  const legacyConfigPaths = new Set(args['legacy-config'].filter(Boolean).map(path => resolve(path)));
  legacyConfigPaths.delete(configPath);
  const managedDir = args['managed-dir'] && resolve(args['managed-dir']);
  const managedProfile = profile === 'production' && managedDir
    ? entry => hostedManagedProfile(entry, managedDir)
    : managedObservabilityProfile;
  const previousManagedDir = args['previous-managed-dir'] && resolve(args['previous-managed-dir']);
  // A custom config may have an older registration rooted at its symlink target.
  // Only that config can migrate entries from the previous install directory.
  const primaryManagedProfile = previousManagedDir
    ? entry => managedProfile(entry) ?? hostedManagedProfile(entry, previousManagedDir)
    : managedProfile;
  const updates = [];

  if (profile === 'replay' && !remove) {
    if (!args['replay-config'] || !args['session-dir']) {
      throw new Error('replay profile requires --replay-config and --session-dir');
    }
    const sessionDir = resolve(args['session-dir']);
    const replayConfigPath = resolve(args['replay-config']);
    const replayConfig = replayConfigWithSession(readJsonObject(replayConfigPath), sessionDir);
    updates.push({ path: replayConfigPath, value: replayConfig });
  }

  for (const legacyConfigPath of legacyConfigPaths) {
    if (!existsSync(legacyConfigPath)) continue;
    updates.push(prepareHostConfigUpdate(legacyConfigPath, config => profile === 'production'
      ? productionConfig(config, managedProfile)
      : pluginConfigWithProfile(config, profile, undefined)));
  }
  const primary = prepareHostConfigUpdate(configPath, config => profile === 'production'
    ? productionConfig(config, primaryManagedProfile, selectedEntry, args['standalone-config'])
    : pluginConfigWithProfile(config, profile, selectedEntry));
  updates.push(primary);
  writeJsonTransaction(updates);

  console.log(`[opencode] ${remove ? 'removed' : 'registered'} ${profile} plugin${selectedEntry ? `: ${selectedEntry}` : ''}`);
  const primaryConfig = primary.value;
  const entries = [primaryConfig.plugin, primaryConfig.plugins].filter(Array.isArray).flat();
  console.log(`[opencode] managed profiles in primary config: ${entries.filter(plugin => managedProfile(plugin) !== undefined).length}`);
}

const invokedPath = process.argv[1] ? resolve(process.argv[1]) : undefined;
if (invokedPath && fileURLToPath(import.meta.url) === invokedPath) main();
