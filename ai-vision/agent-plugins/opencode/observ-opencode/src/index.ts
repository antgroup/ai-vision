import type { Hooks, Plugin } from '@opencode-ai/plugin';
import { isOpenCodeSkillCommand } from '../../command-source.mjs';
import { productionHooks } from './production.js';

export type { ObservOpencodeConfig, TelemetryRuntime } from './production.js';

export const ObservOpencodePlugin: Plugin = async (input, options): Promise<Hooks> => {
  const hooks = await productionHooks(input, options) as unknown as Hooks;
  const beforeCommand = hooks['command.execute.before'];
  if (!beforeCommand) return hooks;
  return {
    ...hooks,
    'command.execute.before': async (commandInput, output) => {
      const __skillCommand = await isOpenCodeSkillCommand(input?.client, input?.directory, commandInput.command);
      const classified = { ...commandInput, __skillCommand };
      await beforeCommand(classified, output);
    },
  };
};

export default ObservOpencodePlugin;
