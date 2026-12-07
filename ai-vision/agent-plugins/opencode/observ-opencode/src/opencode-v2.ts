import type { OpenCodeEvent } from '@opencode/client';
import type { AssistantMessage, Event, SdkError } from './hooks/types.js';
import { logError } from './logger.js';
import { productionHooks } from './production.js';

const eventTypes = [
  'session.created', 'session.deleted', 'session.inbox.enqueued', 'session.inbox.delivered',
  'session.inbox.cancelled', 'session.skill.activated', 'session.step.started', 'session.step.streamed', 'session.step.ended',
  'session.step.failed', 'session.text.ended', 'session.reasoning.ended', 'session.tool.input.started',
  'session.tool.called', 'session.tool.success', 'session.tool.failed', 'session.execution.succeeded',
  'session.execution.failed', 'session.execution.interrupted',
] as const;

interface ServerContext {
  location: { directory: string; workspaceID?: string };
  options: Record<string, unknown>;
  event: {
    subscribe(options: { types: typeof eventTypes; signal: AbortSignal }):
      AsyncIterable<Extract<OpenCodeEvent, { type: typeof eventTypes[number] }>>;
  };
}

function sdkError(error: { message: string; status?: number; retryAfterMs?: number }): SdkError {
  return error.status === undefined
    ? { name: 'UnknownError', data: { message: error.message } }
    : { name: 'APIError', data: { message: error.message, statusCode: error.status, isRetryable: error.retryAfterMs !== undefined } };
}

async function setup(context: ServerContext) {
  const { standaloneConfigPath, ...options } = context.options;
  const hooks = await productionHooks({ directory: context.location.directory }, options,
    typeof standaloneConfigPath === 'string' ? standaloneConfigPath : undefined);
  const onEvent = hooks.event;
  if (!onEvent) return;

  const emit = (event: Event) => onEvent({ event });
  const abort = new AbortController();
  const locations = context.location;
  const active = new Map<string, {
    steps: Map<string, { message: AssistantMessage; streamed?: number }>;
    tools: Map<string, { name: string; input?: Record<string, unknown>; started?: number }>;
  }>();
  const pending = new Map<string, Map<string, { text: string; skills: Array<{ id: string; name: string }> }>>();
  const consume = async () => {
    for await (const event of context.event.subscribe({ types: eventTypes, signal: abort.signal })) {
      const { sessionID } = event.data;
      if (event.location && (event.location.directory !== locations.directory || event.location.workspaceID !== locations.workspaceID)) continue;
      const turn = active.get(sessionID);
      if (!event.location && !turn && !pending.has(sessionID)) continue;
      switch (event.type) {
        case 'session.created': {
          const { title, location, projectID, parentID, agent, version } = event.data;
          await emit({ type: 'session.created', properties: {
            info: { id: sessionID, title: title ?? '', directory: location.directory, projectID, parentID, agent, version },
          } });
          break;
        }
        case 'session.inbox.enqueued': {
          if (event.data.item.type !== 'user') break;
          let prompts = pending.get(sessionID);
          if (!prompts) pending.set(sessionID, prompts = new Map());
          const { text, skills } = event.data.item.payload;
          prompts.set(event.data.inboxID, { text, skills: (skills ?? [])
            .filter(skill => skill.text?.startsWith(`<skill_content name="${skill.name}">\n`))
            .map(({ id, name }) => ({ id, name })) });
          break;
        }
        case 'session.inbox.cancelled':
        case 'session.inbox.delivered': {
          const { inboxID } = event.data;
          const prompts = pending.get(sessionID);
          const prompt = prompts?.get(inboxID);
          prompts?.delete(inboxID);
          if (!prompts?.size) pending.delete(sessionID);
          if (!prompt || event.type === 'session.inbox.cancelled') break;
          active.set(sessionID, { steps: new Map(), tools: new Map() });
          await emit({ type: 'message.updated', properties: {
            info: { id: inboxID, sessionID, role: 'user', time: { created: event.created } },
          } });
          await emit({ type: 'message.part.updated', properties: { sessionID,
            part: { id: event.id, sessionID, messageID: inboxID, type: 'text', text: prompt.text },
          } });
          for (const { id, name } of prompt.skills) {
            await emit({ type: 'observ-opencode.skill.loaded', properties: {
              sessionID, name, callId: `skill__attachment__${inboxID}__${id}`, timestamp: event.created,
            } });
          }
          break;
        }
        case 'session.skill.activated': {
          await emit({ type: 'observ-opencode.skill.loaded', properties: {
            sessionID, name: event.data.name, callId: `skill__activation__${event.id}`, timestamp: event.created,
          } });
          break;
        }
        case 'session.step.started': {
          if (!turn) break;
          const { assistantMessageID: id, model, started } = event.data;
          const message: AssistantMessage = { id, sessionID, role: 'assistant', modelID: model.id,
            providerID: model.providerID, time: { created: started }, cost: 0 };
          turn.steps.set(id, { message });
          await emit({ type: 'message.updated', properties: { info: message } });
          break;
        }
        case 'session.step.streamed': {
          const step = turn?.steps.get(event.data.assistantMessageID);
          if (step) step.streamed = event.created;
          break;
        }
        case 'session.text.ended':
        case 'session.reasoning.ended': {
          const { assistantMessageID: messageID, text } = event.data;
          if (!turn?.steps.has(messageID)) break;
          await emit({ type: 'message.part.updated', properties: { sessionID,
            part: { id: event.id, sessionID, messageID, type: event.type === 'session.text.ended' ? 'text' : 'reasoning', text },
          } });
          break;
        }
        case 'session.step.ended':
        case 'session.step.failed': {
          const step = turn?.steps.get(event.data.assistantMessageID);
          if (!step) break;
          turn?.steps.delete(event.data.assistantMessageID);
          await emit({ type: 'message.updated', properties: { info: {
            ...step.message, time: { ...step.message.time, completed: step.streamed ?? event.created },
            cost: event.data.cost ?? 0, tokens: event.data.tokens, finish: event.data.finish,
            error: event.type === 'session.step.failed' ? sdkError(event.data.error) : undefined,
          } } });
          break;
        }
        case 'session.tool.input.started':
          turn?.tools.set(event.data.id, { name: event.data.name });
          break;
        case 'session.tool.called': {
          const { id, input, executed, assistantMessageID } = event.data;
          const tool = turn?.tools.get(id);
          if (!tool || executed) break;
          tool.input = input;
          tool.started = event.created;
          await emit({ type: 'message.part.updated', properties: { sessionID, part: {
            id: event.id, sessionID, messageID: assistantMessageID, type: 'tool', callID: id, tool: tool.name,
            state: { time: { start: event.created } },
          } } });
          await hooks['tool.execute.before']?.({ tool: tool.name, sessionID, callID: id }, { args: input });
          break;
        }
        case 'session.tool.success':
        case 'session.tool.failed': {
          const { id, assistantMessageID } = event.data;
          const tool = turn?.tools.get(id);
          turn?.tools.delete(id);
          if (tool?.started === undefined) break;
          const failed = event.type === 'session.tool.failed';
          if (!failed) {
            const output = event.data.content.flatMap(part => part.type === 'text' ? [part.text] : []).join('\n');
            await hooks['tool.execute.after']?.({ tool: tool.name, sessionID, callID: id, args: tool.input },
              { output, metadata: event.data.metadata }, undefined, 'v2');
          }
          await emit({ type: 'message.part.updated', properties: { sessionID, part: {
            id: event.id, sessionID, messageID: assistantMessageID, type: 'tool', callID: id, tool: tool.name,
            state: { time: { start: tool.started, end: event.created }, status: failed ? 'error' : 'completed',
              error: failed ? event.data.error.message : undefined, input: tool.input },
          } } });
          break;
        }
        case 'session.execution.failed':
        case 'session.execution.interrupted':
        case 'session.execution.succeeded':
        case 'session.deleted': {
          if (turn) {
            if (event.type === 'session.execution.interrupted') {
              await emit({ type: 'session.error', properties: { sessionID,
                error: { name: 'MessageAbortedError', data: { message: event.data.reason } },
              } });
            } else if (event.type === 'session.execution.failed') {
              await emit({ type: 'session.error', properties: { sessionID, error: sdkError(event.data.error) } });
            }
            active.delete(sessionID);
            await emit({ type: 'session.idle', properties: { sessionID } });
          }
          if (event.type === 'session.deleted') {
            pending.delete(sessionID);
            await emit({ type: 'session.deleted', properties: { info: { id: sessionID } } });
          }
          break;
        }
      }
    }
  };
  const subscription = consume().catch(error => {
    if (!abort.signal.aborted) logError('OpenCode 2 event subscription failed', error);
  });
  return async () => {
    abort.abort();
    await subscription;
  };
}

export default { id: 'observ-opencode', setup };
