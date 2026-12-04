#!/usr/bin/env tsx

import assert from 'node:assert/strict';
import { metrics, SpanStatusCode, trace } from '@opentelemetry/api';
import { InMemorySpanExporter, SimpleSpanProcessor } from '@opentelemetry/sdk-trace-base';
import { NodeTracerProvider } from '@opentelemetry/sdk-trace-node';
import { parseConfig } from '../src/config.js';
import { createHooks, resetHookState } from '../src/core.js';
import { sessionMap } from '../src/hooks/state.js';
import { snapshotToolArguments, toolArgumentValueFor } from '../src/hooks/tool-arguments.js';
import type { TelemetryRuntime } from '../src/telemetry.js';

const records: Array<Record<string, any>> = [];
const exporter = new InMemorySpanExporter();
const provider = new NodeTracerProvider({
  spanProcessors: [new SimpleSpanProcessor(exporter)],
});
const runtime: TelemetryRuntime = {
  tracer: provider.getTracer('tool-call-event-test'),
  meter: metrics.getMeter('tool-call-event-test'),
  logger: {
    emit(record: Record<string, unknown>) {
      records.push(record);
    },
  } as TelemetryRuntime['logger'],
  tracesEnabled: true,
  metricsEnabled: false,
  eventsEnabled: true,
  resolvedUsername: 'tool-call-test',
  resolvedAgentScene: 'test',
  forceFlush: () => provider.forceFlush(),
  shutdown: () => provider.shutdown(),
};
const config = parseConfig({
  enableTelemetry: true,
  collectionMode: 'full',
  tracesConfig: { enabled: true },
  metricsConfig: { enabled: false },
  eventsConfig: { enabled: true },
  otelExporter: { attributes: { 'ant.username': 'tool-call-test' } },
});
const hooks = createHooks(runtime, config, {});
const event = hooks.event as (input: { event: unknown }) => Promise<void>;
const before = hooks['tool.execute.before'] as (
  input: { tool: string; sessionID: string; callID: string },
  output: { args: unknown },
) => Promise<void>;
const after = hooks['tool.execute.after'] as (
  input: { tool: string; sessionID: string; callID: string; args: unknown },
  output: { title: string; output: string; metadata: unknown },
) => Promise<void>;

const sessionID = 'tool-call-event-session';
await event({ event: { type: 'session.created', properties: { info: {
  id: sessionID, projectID: 'test', directory: '.', title: 'tool call', version: 'test',
} } } });
await event({ event: { type: 'message.updated', properties: { info: {
  id: 'tool-call-user', role: 'user', sessionID, time: { created: Date.now() },
} } } });

await before(
  { tool: 'read', sessionID, callID: 'call-read' },
  { args: { filePath: 'README.md' } },
);

const toolCallEvents = records.filter(record => record.attributes?.['event.name'] === 'tool_call');
assert.equal(toolCallEvents.length, 1);
assert.deepEqual(toolCallEvents[0]?.body, { 'event.name': 'tool_call' });
assert.equal(toolCallEvents[0]?.attributes?.['gen_ai.operation.name'], 'execute_tool');
assert.equal(toolCallEvents[0]?.attributes?.['gen_ai.tool.name'], 'read');
assert.equal(toolCallEvents[0]?.attributes?.['gen_ai.tool.call.id'], 'call-read');
assert.equal(toolCallEvents[0]?.attributes?.['agentic.tool.type'], 'builtin');
assert.equal(toolCallEvents[0]?.attributes?.['agentic.tool.name'], 'read');
assert.equal(toolCallEvents[0]?.attributes?.['agentic.tool.raw_name'], 'read');
assert.equal(toolCallEvents[0]?.attributes?.['gen_ai.tool.call.arguments'], '{"filePath":"README.md"}');
assert.equal(toolCallEvents[0]?.attributes?.duration_ms, undefined);
assert.equal(toolCallEvents[0]?.attributes?.['gen_ai.tool.call.result'], undefined);

await before(
  { tool: 'task', sessionID, callID: 'call-task' },
  { args: { subagent_type: 'worker', description: 'delegated work' } },
);
assert.equal(
  records.filter(record => record.attributes?.['event.name'] === 'tool_call').length,
  1,
  'subagent/task execution must not be duplicated as a tool_call event',
);

const oversizedArgs = { query: 'x'.repeat(4 * 1024 * 1024 + 128) };
const oversizedSerializedLength = JSON.stringify(oversizedArgs).length;
await before(
  { tool: 'mcp__github__search', sessionID, callID: 'call-mcp' },
  { args: oversizedArgs },
);
const mcpToolCall = records.find(record =>
  record.attributes?.['event.name'] === 'tool_call'
  && record.attributes?.['gen_ai.tool.call.id'] === 'call-mcp');
assert.ok(mcpToolCall);
assert.equal(mcpToolCall.attributes?.['gen_ai.tool.name'], 'mcp__github__search');
assert.equal(mcpToolCall.attributes?.['agentic.tool.type'], 'mcp');
assert.equal(mcpToolCall.attributes?.['agentic.tool.name'], 'github/search');
assert.equal(mcpToolCall.attributes?.['agentic.tool.raw_name'], 'mcp__github__search');
assert.equal(mcpToolCall.attributes?.['gen_ai.tool.call.arguments'].endsWith('...[truncated]'), true);
assert.equal(
  snapshotToolArguments(parseConfig({ collectionMode: 'privacy' }), oversizedArgs).value,
  '[REDACTED]',
  'the start snapshot must respect privacy mode before serialization is emitted',
);
const splitSignalConfig = parseConfig({ collectionMode: 'full' });
splitSignalConfig.log.events.toolDetails = false;
const splitSignalSnapshot = snapshotToolArguments(splitSignalConfig, { visible: 'span-only' });
assert.equal(toolArgumentValueFor(splitSignalConfig, splitSignalSnapshot, 'span'), '{"visible":"span-only"}');
assert.equal(toolArgumentValueFor(splitSignalConfig, splitSignalSnapshot, 'event'), '[REDACTED]');

const sessionState = sessionMap.get(sessionID);
assert.ok(sessionState);
sessionState.turnCounter = 99;

await after(
  { tool: 'read', sessionID, callID: 'call-read', args: { filePath: 'README.md' } },
  { title: 'read', output: 'ok', metadata: {} },
);
await after(
  { tool: 'mcp__github__search', sessionID, callID: 'call-mcp', args: { query: 'mutated-after-start' } },
  { title: 'search', output: 'ok', metadata: {} },
);
await after(
  { tool: 'task', sessionID, callID: 'call-task', args: { subagent_type: 'worker' } },
  { title: 'failed', output: 'failed', metadata: { error: 'test cleanup' } },
);
await after(
  { tool: 'mcp__filesystem__stat', sessionID, callID: 'call-after-only', args: { path: '/tmp/example' } },
  { title: 'stat', output: 'ok', metadata: {} },
);

const toolResult = records.find(record =>
  record.attributes?.['event.name'] === 'tool_result'
  && record.attributes?.['gen_ai.tool.call.id'] === 'call-read');
assert.ok(toolResult);
assert.equal(toolResult.attributes?.['gen_ai.tool.name'], 'read');
assert.equal(toolResult.attributes?.['agentic.tool.raw_name'], 'read');
assert.equal(
  toolCallEvents[0]?.attributes?.['agentic.turn.number'],
  toolResult?.attributes?.['agentic.turn.number'],
  'tool_call and tool_result must retain the same turn number',
);
assert.equal(
  trace.getSpanContext(toolCallEvents[0]?.context)?.spanId,
  trace.getSpanContext(toolResult?.context)?.spanId,
  'tool_call and tool_result must correlate to the same tool span',
);

const mcpToolResult = records.find(record =>
  record.attributes?.['event.name'] === 'tool_result'
  && record.attributes?.['gen_ai.tool.call.id'] === 'call-mcp');
assert.ok(mcpToolResult);
assert.equal(mcpToolResult.attributes?.['gen_ai.tool.name'], 'mcp__github__search');
assert.equal(mcpToolResult.attributes?.['agentic.tool.name'], 'github/search');
assert.equal(mcpToolResult.attributes?.['agentic.tool.raw_name'], 'mcp__github__search');
assert.equal(
  mcpToolResult.attributes?.['gen_ai.tool.call.arguments'],
  mcpToolCall.attributes?.['gen_ai.tool.call.arguments'],
  'tool_result must reuse the exact bounded argument snapshot emitted by tool_call',
);
assert.notEqual(
  mcpToolResult.attributes?.['gen_ai.tool.call.arguments'],
  JSON.stringify({ query: 'mutated-after-start' }),
);
assert.equal(mcpToolResult.attributes?.['agentic.turn.number'], 1);

const afterOnlyResult = records.find(record =>
  record.attributes?.['event.name'] === 'tool_result'
  && record.attributes?.['gen_ai.tool.call.id'] === 'call-after-only');
assert.ok(afterOnlyResult);
assert.equal(afterOnlyResult.attributes?.['agentic.turn.number'], 1);
assert.equal(afterOnlyResult.attributes?.['gen_ai.tool.name'], 'mcp__filesystem__stat');
assert.equal(afterOnlyResult.attributes?.['agentic.tool.name'], 'filesystem/stat');
assert.equal(afterOnlyResult.attributes?.['agentic.tool.raw_name'], 'mcp__filesystem__stat');
assert.equal(afterOnlyResult.attributes?.['gen_ai.tool.call.arguments'], '{"path":"/tmp/example"}');
assert.equal(
  records.some(record =>
    record.attributes?.['event.name'] === 'tool_call'
    && record.attributes?.['gen_ai.tool.call.id'] === 'call-after-only'),
  false,
  'a terminal callback must not synthesize a historical tool_call event',
);

await event({ event: { type: 'message.part.updated', properties: {
  sessionID,
  part: {
    id: 'fallback-part', sessionID, messageID: 'tool-call-assistant', type: 'tool',
    callID: 'call-fallback', tool: 'mcp__filesystem__stat',
    state: {
      status: 'error', error: 'missing path', input: { path: '/missing' },
      time: { start: Date.now() - 5, end: Date.now() },
    },
  },
} } });
const fallbackResult = records.find(record =>
  record.attributes?.['event.name'] === 'tool_result'
  && record.attributes?.['gen_ai.tool.call.id'] === 'call-fallback');
assert.ok(fallbackResult);
assert.equal(fallbackResult.attributes?.['agentic.turn.number'], 1);
assert.equal(fallbackResult.attributes?.['gen_ai.tool.name'], 'mcp__filesystem__stat');
assert.equal(fallbackResult.attributes?.['agentic.tool.name'], 'filesystem/stat');
assert.equal(fallbackResult.attributes?.['agentic.tool.raw_name'], 'mcp__filesystem__stat');

for (const [callID, metadata] of [
  ['bash-ok', { exit: 0 }],
  ['bash-error', { exit: -1 }],
  ['bash-no-exit', {}],
] as const) {
  await after(
    { tool: 'bash', sessionID, callID, args: { command: 'cat skills/example/SKILL.md' } },
    { title: 'bash', output: '# Example', metadata },
  );
}

config.log.spans.toolOutputs = false;
config.log.events.toolOutputs = false;
const nativeTitle = 'Loaded skill: Weather';
const nativeOutput = '<skill_content name="Weather">\n# Skill: Weather\n</skill_content>';
const nativeMetadata = { name: 'Weather', dir: '/skills/weather' };
const skillCases = [
  { callID: 'load-lower', tool: 'skill', metadata: nativeMetadata, type: 'skill' },
  { callID: 'load-title', tool: 'Skill', metadata: nativeMetadata, type: 'skill' },
  { callID: 'load-upper', tool: 'SKILL', metadata: nativeMetadata, type: 'skill' },
  { callID: 'load-mixed', tool: 'sKiLl', metadata: nativeMetadata, type: 'skill' },
  { callID: 'load-after-only', tool: 'skill', metadata: nativeMetadata, type: 'skill' },
  { callID: 'load-error', tool: 'Skill', metadata: { ...nativeMetadata, error: 'denied' }, type: 'builtin' },
  { callID: 'load-no-name', tool: 'SKILL', metadata: {}, type: 'builtin' },
  { callID: 'load-redacted-name', tool: 'skill', metadata: { ...nativeMetadata, name: '[REDACTED]' }, type: 'builtin' },
  { callID: 'load-no-directory', tool: 'skill', metadata: { name: 'Weather' }, type: 'builtin' },
  { callID: 'load-mcp', tool: 'mcp__example__skill', metadata: nativeMetadata, type: 'mcp' },
  { callID: 'load-suffix', tool: 'skill_search', metadata: nativeMetadata, type: 'mcp' },
  { callID: 'training-lookup', tool: 'skill', metadata: { name: 'forecast-training' }, type: 'builtin',
    title: 'Training directory lookup', output: 'Training directory: enrolled' },
  { callID: 'lookup-with-directory', tool: 'skill', metadata: nativeMetadata, type: 'builtin', output: 'Weather directory lookup' },
] as const;
for (const skillCase of skillCases) {
  const { callID, tool, metadata } = skillCase;
  const args = { name: 'weather' };
  if (callID !== 'load-after-only') {
    await before({ tool, sessionID, callID }, { args });
  }
  await after(
    { tool, sessionID, callID, args },
    { title: 'title' in skillCase ? skillCase.title : nativeTitle,
      output: 'output' in skillCase ? skillCase.output : nativeOutput, metadata },
  );
}

await before({ tool: 'sKiLl', sessionID, callID: 'load-denied' }, { args: { name: 'Weather' } });
await event({ event: { type: 'message.part.updated', properties: {
  sessionID,
  part: {
    id: 'skill-error-part', sessionID, messageID: 'tool-call-assistant', type: 'tool',
    callID: 'load-denied', tool: 'sKiLl',
    state: { status: 'error', error: 'denied', input: { name: 'Weather' } },
  },
} } });

await event({ event: { type: 'session.idle', properties: { sessionID } } });
await runtime.forceFlush();
const spans = exporter.getFinishedSpans();
const mcpSpan = spans.find(span => span.attributes['gen_ai.tool.call.id'] === 'call-mcp');
assert.ok(mcpSpan);
assert.equal(mcpSpan.name, 'mcp github/search');
assert.equal(mcpSpan.attributes['gen_ai.tool.name'], 'mcp__github__search');
assert.equal(mcpSpan.attributes['agentic.tool.name'], 'github/search');
assert.equal(mcpSpan.attributes['agentic.tool.raw_name'], 'mcp__github__search');
assert.equal(mcpSpan.attributes['gen_ai.tool.call.arguments'], mcpToolCall.attributes?.['gen_ai.tool.call.arguments']);
assert.equal(mcpSpan.attributes['agentic.tool.input.truncated'], true);
assert.equal(mcpSpan.attributes['agentic.tool.input.original_length'], oversizedSerializedLength);

const fallbackSpan = spans.find(span => span.attributes['gen_ai.tool.call.id'] === 'call-fallback');
assert.ok(fallbackSpan);
assert.equal(fallbackSpan.name, 'mcp filesystem/stat');
assert.equal(fallbackSpan.attributes['gen_ai.tool.name'], 'mcp__filesystem__stat');
assert.equal(fallbackSpan.attributes['agentic.tool.raw_name'], 'mcp__filesystem__stat');

const afterOnlySpan = spans.find(span => span.attributes['gen_ai.tool.call.id'] === 'call-after-only');
assert.ok(afterOnlySpan);
assert.equal(afterOnlySpan.attributes['gen_ai.tool.name'], 'mcp__filesystem__stat');
assert.equal(afterOnlySpan.attributes['agentic.tool.raw_name'], 'mcp__filesystem__stat');

for (const { callID, tool, type } of skillCases) {
  const matchingSpans = spans.filter(span => span.attributes['gen_ai.tool.call.id'] === callID);
  assert.equal(matchingSpans.length, 1, callID);
  const [span] = matchingSpans;
  assert.ok(span);
  assert.equal(span.attributes['gen_ai.tool.name'], tool);
  assert.equal(span.attributes['agentic.tool.raw_name'], tool);
  assert.equal(span.attributes['agentic.tool.type'], type, callID);
  const completed = records.filter(record =>
    record.attributes?.['event.name'] === 'tool_result'
    && record.attributes?.['gen_ai.tool.call.id'] === callID);
  assert.equal(completed.length, 1, callID);
  assert.equal(completed[0]?.attributes?.['agentic.tool.type'], type, callID);
  if (type === 'skill') {
    assert.equal(span.name, 'skill Weather');
    assert.equal(span.attributes['agentic.tool.name'], 'Weather');
    assert.equal(span.attributes['agentic.tool.id'], callID);
    assert.equal(span.attributes['gen_ai.tool.call.result'], '[REDACTED]');
    assert.equal(completed[0]?.attributes?.['agentic.tool.name'], 'Weather');
    const started = records.find(record =>
      record.attributes?.['event.name'] === 'tool_call'
      && record.attributes?.['gen_ai.tool.call.id'] === callID);
    if (callID === 'load-after-only') {
      assert.equal(started, undefined);
    } else {
      assert.equal(started?.attributes?.['agentic.tool.type'], 'builtin');
      assert.equal(trace.getSpanContext(started?.context)?.spanId, span.spanContext().spanId);
    }
  }
}
const denied = spans.find(span => span.attributes['gen_ai.tool.call.id'] === 'load-denied');
assert.equal(denied?.status.code, SpanStatusCode.ERROR);
assert.equal(denied?.attributes['agentic.tool.type'], 'builtin');
const turnSpan = spans.find(span => span.name === 'Turn 1');
const tags = turnSpan?.attributes['langfuse.trace.tags'];
assert.ok(Array.isArray(tags));
assert.deepEqual(tags.filter(tag => typeof tag === 'string' && tag.startsWith('skill:')), ['skill:Weather']);
assert.ok(!tags.includes('mcp:skill'));

for (const [callID, exit, status] of [
  ['bash-ok', 0, SpanStatusCode.OK],
  ['bash-error', -1, SpanStatusCode.ERROR],
  ['bash-no-exit', undefined, SpanStatusCode.OK],
] as const) {
  const shellSpan = spans.find(span => span.attributes['gen_ai.tool.call.id'] === callID);
  assert.ok(shellSpan);
  assert.equal(shellSpan.attributes['code.tool.exit_code'], exit);
  assert.equal(shellSpan.status.code, status);
}

resetHookState();
await runtime.shutdown();
