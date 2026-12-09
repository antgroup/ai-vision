import type { Hooks, Plugin, PluginInput } from '@opencode-ai/plugin';
import { assertCoreApiCompatible } from './compatibility.js';
import { createTranscriptHooks } from './decorator.js';
import { transcriptRecorderFromEnvironment } from './transcript.js';
import { resolveReplayPluginConfig } from './local-config.js';
import { initLogger } from './logger.js';
import { isOpenCodeSkillCommand } from '../../command-source.mjs';

export const OpencodeReplayPlugin: Plugin = async (
  input: PluginInput,
  options?: Record<string, unknown>,
): Promise<Hooks> => {
  const resolved = resolveReplayPluginConfig(options);
  initLogger(resolved.local.debug);
  if (!resolved.local.captureEnabled) return {};
  assertCoreApiCompatible();

  const record = transcriptRecorderFromEnvironment(resolved.local.collectionMode, resolved.local.sessionDir);
  return {
    ...createTranscriptHooks(record) as Hooks,
    'command.execute.before': async (commandInput, output) => {
      const isSkill = await isOpenCodeSkillCommand(input?.client, input?.directory, commandInput.command);
      record(commandInput.sessionID, 'command.execute.before', { ...commandInput, __skillCommand: isSkill }, output);
    },
  };
};

export default OpencodeReplayPlugin;
