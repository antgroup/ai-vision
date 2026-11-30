import assert from 'node:assert/strict';
import { mkdtemp, mkdir, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import test from 'node:test';

import { claimLauncherTurn, drainNative, exportLauncherTurn, nativeConfigPath, nativeProfile, observeDesktop, observeHook } from '../native.mjs';

async function lab(t) {
  const profile = await mkdtemp(join(tmpdir(), 'aiv-mcode-hooks-'));
  t.after(() => rm(profile, { recursive: true, force: true }));
  const ingestConfig = nativeConfigPath(profile);
  await mkdir(dirname(ingestConfig), { recursive: true });
  const config = { base_url: 'https://example.invalid', endpoint: 'https://example.invalid/collector',
    space_id: 'test-space', agent_uuid: 'test-agent', agent_credential: 'scope-test-only', collection_mode: 'privacy' };
  await writeFile(ingestConfig, JSON.stringify(config));
  const sid = 'mvs_native', tid = 'turn-native', now = Date.now();
  const sessionDir = join(profile, 'v2', 'sessions', '2026', '11', '30', '01-02-03-session_' + Buffer.from(sid).toString('base64url'));
  await mkdir(sessionDir, { recursive: true });
  const history = join(sessionDir, 'messages.jsonl');
  const sent = [];
  const opts = { profile, ingestConfig, schedule: false, now, send: async trace => { sent.push(trace); } };
  const hook = (kind, props = {}) => observeHook({ hook_event_name: kind, session_id: sid, turn_id: tid, ...props }, opts);
  const event = (type, status) => observeDesktop({ type, status, sessionId: sid, turnId: tid }, opts);
  async function setHostState(status) {
    const dir = join(profile, 'v2', 'sqlite');
    await mkdir(dir, { recursive: true });
    const db = new DatabaseSync(join(dir, 'runtime-state.sqlite'));
    try {
      db.exec('CREATE TABLE IF NOT EXISTS local_runtime_turn_ingress(session_id TEXT, turn_id TEXT, status TEXT, completed_at_ms INTEGER)');
      db.exec('DELETE FROM local_runtime_turn_ingress');
      db.prepare('INSERT INTO local_runtime_turn_ingress VALUES (?,?,?,?)').run(sid, tid, status, now + 200);
    } finally {
      db.close();
    }
  }
  return { opts, sid, tid, now, sent, config, hook, event, setHostState, history };
}

const attrs = span => Object.fromEntries(span.attributes.map(({ key, value }) => [key, value.stringValue ?? value.intValue]));

test('uses host-authoritative settlement, retains per-response usage and deduplicates simultaneous desktop and native delivery', async t => {
  const { opts, sid, tid, now, sent, hook, event, setHostState, history } = await lab(t);
  const secret = 'private tool contents (fixture)';
  const input = { tool_name: 'bash', tool_use_id: 'call-1', tool_input: { command: secret } };
  hook('UserPromptSubmit', { prompt: secret });
  hook('PreToolUse', input);
  hook('PreToolUse', input);
  event('turn.started');
  hook('Stop');
  await setHostState('accepted');
  assert.equal(await drainNative(opts), 1);
  assert.equal(sent.length, 0);
  const row = (message_id, message) => JSON.stringify({ session_id: sid, turn_id: tid, message_id, message });
  const message = (time, input, output) => ({ role: 'assistant', model: 'test-model', provider: 'test',
    timestamp: time, content: [], stopReason: 'toolUse', usage: { input, output, cacheRead: 2 } });
  await writeFile(history, [row('user', { role: 'user', timestamp: now, content: secret }),
    row('one', message(now + 5, 8, 4)), row('two', message(now + 75, 15, 9))].join('\n'));
  await setHostState('aborted'); // no Stop is fired when a running tool is cancelled
  event('turn.finished', 'aborted');
  await Promise.all([drainNative(opts), drainNative(opts)]);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].status, 'cancelled');
  const [root, ...children] = sent[0].request.resourceSpans[0].scopeSpans[0].spans;
  assert.equal(attrs(root)['agentic.turn.trigger'], 'interactive');
  assert.deepEqual(children.filter(s => s.kind === 3).map(s => attrs(s)['gen_ai.usage.input_tokens']), ['10', '17']);
  assert.deepEqual(children.filter(s => s.kind === 3).map(s => attrs(s)['gen_ai.usage.output_tokens']), ['4', '9']);
  const tools = children.filter(s => s.kind === 1);
  assert.equal(tools.length, 1);
  assert.equal(attrs(tools[0])['error.type'], 'cancelled');
  assert.equal(JSON.stringify(sent).includes(secret), false);
  const state = join(dirname(opts.ingestConfig), 'native');
  const [ledger] = await readdir(state);
  const bytes = await readFile(join(state, ledger));
  assert.equal(bytes.includes(Buffer.from(secret)), false);
  assert.equal(bytes.includes(Buffer.from('scope-test-only')), false);
  event('turn.finished', 'aborted');
  assert.equal(await drainNative(opts), 0);
  assert.equal(sent.length, 1);
});

test('desktop can settle an observed turn without CLI or host database; failed ingest can retry', async t => {
  const { opts, sent, event } = await lab(t);
  event('turn.started');
  event('turn.finished', 'aborted');
  await assert.rejects(drainNative({ ...opts, send: async () => { throw Error('offline'); } }), /offline/);
  assert.equal(await drainNative(opts), 0);
  assert.equal(sent[0].status, 'cancelled');
  assert.equal(sent[0].request.resourceSpans[0].scopeSpans[0].spans.length, 1);
  assert.equal(await drainNative(opts), 0);
  assert.equal(sent.length, 1);
});

test('the launcher owns its observed turn even when MiniMax strips the launcher environment variable', async t => {
  const { opts, sid, tid, sent, hook, setHostState } = await lab(t);
  hook('UserPromptSubmit');
  claimLauncherTurn(opts, sid, tid);
  await setHostState('completed');
  assert.equal(await drainNative(opts), 1);
  assert.equal(sent.length, 0);
  const trace = { sessionId: sid, turnId: tid, traceId: 'launcher_trace' };
  assert.equal(await exportLauncherTurn(trace, opts), true);
  hook('Stop');
  assert.equal(await drainNative(opts), 0);
  assert.equal(await exportLauncherTurn(trace, opts), false);
  assert.deepEqual(sent, [trace]);
});

test('rotating or removing a grant does not export the previous installation’s pending turn', async t => {
  const { opts, config, sent, event } = await lab(t);
  event('turn.started');
  event('turn.finished', 'finished');
  await writeFile(opts.ingestConfig, JSON.stringify({ ...config, agent_credential: 'new' }));
  assert.equal(await drainNative(opts), 0);
  await rm(opts.ingestConfig);
  assert.equal(event('turn.started'), false);
  assert.deepEqual(sent, []);
});

test('resolves a non-default active profile from the host-owned Hook data directory', () => {
  const custom = join(tmpdir(), 'custom profile');
  const data = join(custom, 'v2', 'plugin-data', 'hooks', 'aivision-minimax');
  assert.equal(nativeProfile({ PLUGIN_DATA: data }, join(tmpdir(), 'cache', 'plugin')), custom);
  assert.equal(nativeProfile({ PLUGIN_DATA: join(custom, 'other-layout') }, join(custom, 'cache', 'plugin')), undefined);
});

test('launcher keeps supporting legacy SpaceKey installs without authorizing native collection', async t => {
  const { opts, config, sent, sid, tid, hook } = await lab(t);
  const { agent_credential, ...legacy } = config;
  await writeFile(opts.ingestConfig, JSON.stringify({ ...legacy, space_key: 'fixture-only' }));
  hook('UserPromptSubmit');
  assert.equal(await drainNative(opts), 0);
  claimLauncherTurn(opts, sid, tid);
  const trace = { sessionId: sid, turnId: tid, traceId: 'launcher-only' };
  assert.equal(await exportLauncherTurn(trace, opts), true);
  assert.deepEqual(sent, [trace]);
});

test('unknown host schema leaves the turn pending and releases the worker without an inferred outcome', async t => {
  const { opts, sent, now } = await lab(t);
  observeHook({ hook_event_name: 'Stop', session_id: 's', turn_id: 't' }, { ...opts, now: now - 31000 });
  assert.equal(await drainNative(opts), 0);
  assert.deepEqual(sent, []);
  observeDesktop({ type: 'turn.finished', status: 'finished', sessionId: 's', turnId: 't' }, opts);
  assert.equal(await drainNative(opts), 0);
  assert.equal(sent[0].status, 'succeeded');
});

test('a desktop terminal notification waits for a known active host transaction', async t => {
  const { opts, sent, event, setHostState } = await lab(t);
  await setHostState('accepted');
  event('turn.finished', 'finished');
  assert.equal(await drainNative(opts), 1);
  assert.equal(sent.length, 0);
  await setHostState('completed');
  assert.equal(await drainNative(opts), 0);
  assert.equal(sent.length, 1);
});

test('matches host model durations by tool identity even if the display projection names the next response', async () => {
  const { hostModelTimings } = await import('../native-store.mjs');
  const db = new DatabaseSync(':memory:');
  try {
    db.exec('CREATE TABLE local_runtime_message_rows(session_id TEXT,turn_id TEXT,role TEXT,data_json TEXT)');
    const add = (canonical, ids, duration) => db.prepare('INSERT INTO local_runtime_message_rows VALUES(?,?,?,?)')
      .run('session', 'turn', 'assistant', JSON.stringify({ canonical_message_id: canonical,
        tool_calls: ids.map(tool_call_id => ({ tool_call_id })), usage: { request_duration_ms: duration } }));
    add('second', ['first-tool'], 89);
    add(null, ['second-tool'], 21);
    add('final', [], 55);
    add('duplicate', [], 4);
    add('duplicate', [], 12);
    const rows = [['first', 'first-tool'], ['second', 'second-tool'], ['final'], ['duplicate'], ['unmatched']].map(([message_id, id]) =>
      ({ turn_id: 'turn', message_id, message: { role: 'assistant', content: id ? [{ type: 'toolCall', id }] : [] } }));
    const data = hostModelTimings(db, 'session', 'turn', rows);
    assert.deepEqual(data.map(event => [event.messageId, event.requestDurationMs]), [['first', 89], ['second', 21], ['final', 55]]);
  } finally { db.close(); }
});
