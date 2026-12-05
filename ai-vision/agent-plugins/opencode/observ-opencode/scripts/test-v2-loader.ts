import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import plugin from 'observ-opencode/server';

interface Span {
  spanId: string;
  parentSpanId?: string;
  status: { code: number };
  attributes: Array<{ key: string; value: { stringValue?: string; intValue?: string } }>;
}

const mode = process.argv[2];
assert.ok(mode === 'full' || mode === 'privacy');
assert.equal(plugin.id, 'observ-opencode');
const directory = mkdtempSync(join(tmpdir(), 'observ-opencode-v2-'));
const standaloneConfigPath = join(directory, 'observ-opencode.json');
const spans: Span[] = [];
const server = createServer(async (request, response) => {
  const chunks = [];
  for await (const chunk of request) chunks.push(chunk);
  if (request.url === '/v1/traces') {
    const payload = JSON.parse(Buffer.concat(chunks).toString());
    for (const resource of payload.resourceSpans) {
      for (const scope of resource.scopeSpans) spans.push(...scope.spans);
    }
  }
  response.writeHead(200, { 'content-type': 'application/json' }).end('{}');
});

function* events(sessionID: string, directory: string, scenario: 'read' | 'skill' | 'impostor' = 'read') {
  let sequence = 0;
  const started = Date.now();
  const event = (type: string, data: object, scoped = true) => ({
    type, id: `event-${sessionID}-${++sequence}`, created: started + sequence,
    location: scoped ? { directory } : undefined, data: { sessionID, ...data },
  });
  const inboxID = `prompt-${sessionID}`;
  const first = { assistantMessageID: `first-${sessionID}` };
  const final = { assistantMessageID: `final-${sessionID}` };
  const tool = { ...first, id: `call-${sessionID}`, executed: false };
  const step = { started, agent: 'build', model: { id: 'fixture', providerID: 'test' } };
  const tokens = { input: 16, output: 1, reasoning: 0, cache: { read: 0, write: 0 } };
  const skill = { id: 'scope-189', name: 'scope-189' };
  const attachment = { ...skill, text: '<skill_content name="scope-189">\nattachment body' };
  if (scenario === 'skill') {
    const activation = event('session.skill.activated', { ...skill, text: 'activation body' });
    yield activation;
    yield activation;
    const cancelled = { inboxID: `cancelled-${sessionID}` };
    yield event('session.inbox.enqueued', { ...cancelled, item: {
      type: 'user', payload: { text: 'cancelled prompt', skills: [attachment] }, delivery: 'queue',
    } });
    yield event('session.inbox.cancelled', cancelled);
  }
  yield event('session.inbox.enqueued', { inboxID, item: { type: 'user', payload: { text: 'fixture prompt',
    skills: scenario === 'skill' ? [attachment, attachment, { id: 'unresolved', name: 'unresolved' }] : undefined },
    delivery: 'steer' } });
  yield event('session.inbox.delivered', { inboxID });
  yield event('session.step.started', { ...first, ...step });
  yield event('session.tool.input.started', { ...tool, name: scenario === 'read' ? 'read' : 'skill' });
  yield event('session.tool.called', { ...tool, input: scenario === 'read' ? { path: 'fixture arguments' } : { id: skill.id } });
  yield event('session.step.streamed', first);
  const result = event('session.tool.success', { ...tool, content: [{ type: 'text', text:
    scenario === 'read' ? 'fixture result' : '<skill_content name="scope-189">\nfixture skill output' }],
  metadata: scenario === 'skill' ? { directory: `${directory}/.opencode/skills/scope-189`, name: skill.name } : undefined });
  yield result;
  if (scenario === 'skill') yield result;
  yield event('session.step.ended', { ...first, tokens, finish: 'tool-calls', cost: 0 });
  yield event('session.step.started', { ...final, ...step, started: started + sequence });
  yield event('session.text.ended', { ...final, ordinal: 0, text: 'fixture response' });
  yield event('session.step.streamed', final);
  yield event('session.step.ended', { ...final, tokens, finish: 'stop', cost: 0 });
  yield event('session.execution.succeeded', {}, false);
}

const attribute = (span: Span, key: string) => {
  const value = span.attributes.find(attribute => attribute.key === key)?.value;
  return value?.stringValue ?? value?.intValue;
};

try {
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const endpoint = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  process.env.OBSERV_OPENCODE_STATE_DIR = directory;
  const config = {
    enableTelemetry: true, collectionMode: mode, logDir: directory,
    otelExporter: { endpoint, protocol: 'http/json' },
    tracesConfig: { enabled: true, endpoint: `${endpoint}/v1/traces` },
    eventsConfig: { enabled: false }, metricsConfig: { enabled: false },
    log: { spans: { userPrompts: true, modelOutputs: true, toolDetails: true, toolOutputs: true } },
  };
  writeFileSync(standaloneConfigPath, JSON.stringify(config));
  const otherMode = mode === 'full' ? 'privacy' : 'full';
  const otherConfigPath = join(directory, 'other-config.json');
  writeFileSync(otherConfigPath, JSON.stringify({ ...config, collectionMode: otherMode }));

  let consumed!: () => void;
  const complete = new Promise<void>(resolve => { consumed = resolve; });
  let signal: AbortSignal | undefined;
  const opening = plugin.setup({
    location: { directory }, options: { standaloneConfigPath },
    event: { async *subscribe(options: { signal: AbortSignal; types: string[] }) {
      signal = options.signal;
      assert.ok(options.types.includes('session.skill.activated'));
      try {
        yield* events('foreign', join(directory, 'other-workspace'), 'skill');
        yield* events('fixture', directory);
        yield* events('skill-fixture', directory, 'skill');
        yield* events('impostor', directory, 'impostor');
      } finally {
        consumed();
      }
    } },
  } as unknown as Parameters<typeof plugin.setup>[0]);

  let blockedSubscriptions = 0;
  const blockedDirectory = join(directory, 'blocked-workspace');
  const blockedContext = {
    location: { directory: blockedDirectory }, options: { standaloneConfigPath: otherConfigPath },
    event: { subscribe() {
      blockedSubscriptions++;
      throw new Error('A workspace with incompatible settings must not subscribe');
    } },
  } satisfies Parameters<typeof plugin.setup>[0];
  const conflict = assert.rejects(plugin.setup(blockedContext), {
    message: `OpenCode telemetry collection mode conflict: this process is configured for ${mode}, `
      + `but this workspace requested ${otherMode}. Use separate OpenCode processes for different modes.`,
  });
  const cleanup = await opening;
  await conflict;
  await assert.rejects(plugin.setup(blockedContext), /collection mode conflict/);
  assert.equal(await plugin.setup({ ...blockedContext, options: { ...blockedContext.options, enableTelemetry: false } }), undefined);
  assert.equal(blockedSubscriptions, 0);

  assert.equal(typeof cleanup, 'function');
  await complete;
  await cleanup?.();
  assert.equal(signal?.aborted, true);

  const sameModeDirectory = join(directory, 'compatible-workspace');
  let compatibleConsumed!: () => void;
  const compatibleComplete = new Promise<void>(resolve => { compatibleConsumed = resolve; });
  const compatibleCleanup = await plugin.setup({
    location: { directory: sameModeDirectory },
    options: { standaloneConfigPath: otherConfigPath, collectionMode: mode },
    event: { async *subscribe() {
      try {
        yield* events('compatible', sameModeDirectory, 'skill');
      } finally {
        compatibleConsumed();
      }
    } },
  } as unknown as Parameters<typeof plugin.setup>[0]);
  assert.equal(typeof compatibleCleanup, 'function');
  await compatibleComplete;
  await compatibleCleanup?.();

  const sessionSpans = (id: string) => spans.filter(span => attribute(span, 'gen_ai.conversation.id') === id);
  assert.equal(sessionSpans('foreign').length, 0);
  const readSpans = sessionSpans('fixture');
  assert.equal(readSpans.length, 4);
  const turn = readSpans.find(span => attribute(span, 'gen_ai.span.kind') === 'CHAT');
  assert.ok(turn);
  const generations = readSpans.filter(span => attribute(span, 'gen_ai.span.kind') === 'LLM');
  assert.equal(generations.length, 2);
  for (const generation of generations) assert.equal(Number(attribute(generation, 'gen_ai.usage.input_tokens')), 16);
  const tool = readSpans.find(span => attribute(span, 'gen_ai.tool.name') === 'read');
  assert.ok(tool);
  for (const span of [...generations, tool]) assert.equal(span.parentSpanId, turn.spanId);
  for (const content of ['fixture prompt', 'fixture arguments', 'fixture result', 'fixture response']) {
    assert.equal(JSON.stringify(readSpans).includes(content), mode === 'full', content);
  }
  const skillSpans = sessionSpans('skill-fixture');
  const skillTurn = skillSpans.find(span => attribute(span, 'gen_ai.span.kind') === 'CHAT');
  assert.ok(skillTurn);
  const skills = skillSpans.filter(span => attribute(span, 'agentic.tool.type') === 'skill');
  assert.equal(skills.length, 3);
  const calls = new Map(skills.map(span => [attribute(span, 'gen_ai.tool.call.id'), span]));
  assert.equal(calls.size, 3);
  for (const skill of skills) {
    assert.equal(attribute(skill, 'agentic.tool.name'), 'scope-189');
    assert.equal(skill.status.code, 1, `Successful Skill ${attribute(skill, 'gen_ai.tool.call.id')} must export OTLP OK`);
  }
  assert.equal(calls.get('skill__activation__event-skill-fixture-1')?.parentSpanId || undefined, undefined);
  assert.ok(calls.has('skill__activation__event-skill-fixture-1'));
  assert.equal(calls.get('skill__attachment__prompt-skill-fixture__scope-189')?.parentSpanId, skillTurn.spanId);
  assert.equal(calls.get('call-skill-fixture')?.parentSpanId, skillTurn.spanId);
  assert.equal(JSON.stringify(skillSpans).includes('fixture skill output'), mode === 'full');
  assert.doesNotMatch(JSON.stringify(skillSpans), /activation body|attachment body|cancelled prompt/);
  const compatibleSpans = sessionSpans('compatible');
  assert.equal(compatibleSpans.filter(span => attribute(span, 'agentic.tool.type') === 'skill').length, 3);
  for (const content of ['fixture prompt', 'fixture skill output', 'fixture response']) {
    assert.equal(JSON.stringify(compatibleSpans).includes(content), mode === 'full', content);
  }
  assert.equal(sessionSpans('impostor').filter(span => attribute(span, 'agentic.tool.type') === 'skill').length, 0);
  const impostor = sessionSpans('impostor').find(span => attribute(span, 'gen_ai.tool.name') === 'skill');
  assert.ok(impostor);
  assert.equal(attribute(impostor, 'agentic.tool.type'), 'builtin');
  console.log(`OpenCode v2 server bundle test passed (${mode})`);
} finally {
  server.close();
  rmSync(directory, { recursive: true, force: true });
}
